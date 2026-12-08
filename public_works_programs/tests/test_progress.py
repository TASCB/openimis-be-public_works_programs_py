"""Subproject progress and completion (SRS FR 3.1.6, 3.1.22-3.1.27): sector data sheets, site photos, monthly
progress updates, the completion report and its review, and completion certificates."""
import base64
import datetime
import shutil
import tempfile
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from public_works_programs.apps import PublicWorksProgramsConfig
from public_works_programs.schema import Query
from public_works_programs.tests import test_muster_days as days
from public_works_programs.workflow import execute
from public_works_programs.workflow_models import (PwpCertificate, PwpCompletionReport, PwpMuster, PwpProgressUpdate,
                                                   PwpSector, PwpSpd, PwpSpdPhoto)

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64).decode()
MEDIA = tempfile.mkdtemp(prefix="pwp-photos-")

FIELDS = [{"key": "road_length", "label": "Road length", "type": "number", "unit": "km", "required": True,
           "output": True},
          {"label": "Surface", "type": "text"}]


@override_settings(ROW_SECURITY=False, MEDIA_ROOT=MEDIA)
class ProgressTest(TestCase):
    setUpTestData = days.MusterDayTest.__dict__["setUpTestData"]
    register = days.MusterDayTest.register
    prepare = days.MusterDayTest.prepare
    person = days.MusterDayTest.person
    date = days.MusterDayTest.date
    save = days.MusterDayTest.save
    present = days.MusterDayTest.present
    everyone = days.MusterDayTest.everyone

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        days.MusterDayTest.setUp(self)
        # these tests hold the baseline photo rule on
        baseline = patch.object(PublicWorksProgramsConfig, "baseline_photo_required", True)
        baseline.start()
        self.addCleanup(baseline.stop)

    def info(self, user=None):
        return SimpleNamespace(context=SimpleNamespace(user=user or self.paa))

    def photo(self, kind, **extra):
        return execute(self.paa, "upload_photo", dict({"spd_id": str(self.spd.pk), "kind": kind, "content": PNG,
                                                       "taken_on": str(self.date(1))}, **extra))

    def worked_and_approved(self):
        """A one-day muster roll, recorded, submitted (with its baseline photo) and approved."""
        self.prepare(working_days=1)
        self.photo("BASELINE", taken_on=str(self.date(2)))
        self.save(1, self.date(1), self.everyone())
        execute(self.paa, "submit_muster", {"id": self.muster.pk})
        execute(self.paa, "paa_muster", {"id": self.muster.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_muster", {"id": self.muster.pk, "decision": "APPROVED"})

    def completed(self):
        self.worked_and_approved()
        self.photo("COMPLETION")
        report = execute(self.paa, "save_completion", {
            "spd_id": str(self.spd.pk), "outcome": "COMPLETED", "completion_date": str(self.date(1)),
            "cmc_signoff_by": "Asha Chair", "cmc_signoff_on": str(self.date(1)), "outputs": {"road_length": "2.5"}})
        execute(self.paa, "submit_completion", {"id": report["id"]})
        execute(self.paa, "paa_completion", {"id": report["id"], "decision": "APPROVED"})
        execute(self.tmu, "tmu_completion", {"id": report["id"], "decision": "APPROVED"})
        self.spd.refresh_from_db()
        return PwpCompletionReport.objects.get(pk=report["id"])

    def roads_with_data_sheet(self):
        from public_works_programs.progress import clean_data_sheet_fields
        PwpSector.objects.filter(pk=self.sector.pk).update(data_sheet_fields=clean_data_sheet_fields(FIELDS))

    # --- data sheets -------------------------------------------------------------------------------------------

    def test_sector_data_sheet_is_proposed_reviewed_and_checked_on_capture(self):
        change = execute(self.paa, "propose_sector", {"id": str(self.sector.pk), "code": "ROADS", "name": "Roads",
                                                      "data_sheet_fields": FIELDS})
        execute(self.tmu, "review_sector_change", {"id": change["id"], "decision": "APPROVED"})
        self.sector.refresh_from_db()
        self.assertEqual([f["key"] for f in self.sector.data_sheet_fields], ["road_length", "surface"])
        with self.assertRaisesMessage(ValidationError, "must be a number"):
            execute(self.paa, "propose_sector", {"code": "WATER", "name": "Water", "data_sheet_fields": [
                {"key": "wells", "label": "Wells", "type": "text", "output": True}]})
        self.register()
        capture = {"programme_id": self.programme.pk, "location_id": self.location.pk, "name": "Road", "sector": "Roads",
                   "budget": "1", "start_date": self.programme.start_date, "end_date": self.programme.end_date}
        with self.assertRaisesMessage(ValidationError, "Fill in the Roads data sheet: Road length"):
            execute(self.paa, "capture_spd", dict(capture, client_reference=str(uuid4()), details={}))
        with self.assertRaisesMessage(ValidationError, "Road length must be a number"):
            execute(self.paa, "capture_spd", dict(capture, client_reference=str(uuid4()),
                                                  details={"road_length": "far"}))
        result = execute(self.paa, "capture_spd", dict(capture, client_reference=str(uuid4()),
                                                       details={"road_length": "3"}))
        self.assertEqual(PwpSpd.objects.get(pk=result["id"]).details["road_length"], "3")
        sectors = Query().resolve_pwp_sectors(self.info())["sectors"]
        self.assertEqual(next(s for s in sectors if s["code"] == "ROADS")["data_sheet_fields"][0]["unit"], "km")

    # --- photos ------------------------------------------------------------------------------------------------

    def test_muster_roll_needs_a_baseline_photo_and_the_work_starts_with_the_first_roll(self):
        self.prepare(working_days=1)
        self.spd.refresh_from_db()
        self.assertEqual(self.spd.implementation_status, "IN_PROGRESS")
        self.save(1, self.date(1), self.everyone())
        with self.assertRaisesMessage(ValidationError, "baseline photo"):
            execute(self.paa, "submit_muster", {"id": self.muster.pk})
        with self.assertRaisesMessage(ValidationError, "JPEG, PNG or WebP"):
            execute(self.paa, "upload_photo", {"spd_id": str(self.spd.pk), "kind": "BASELINE",
                                               "content": base64.b64encode(b"%PDF-1.4 not an image").decode()})
        with self.assertRaisesMessage(ValidationError, "both latitude and longitude"):
            self.photo("BASELINE", latitude="-6.8")
        photo = self.photo("BASELINE", latitude="-6.8", longitude="39.28")
        execute(self.paa, "submit_muster", {"id": self.muster.pk})
        self.assertEqual(PwpMuster.objects.get(pk=self.muster.pk).status, "IN_REVIEW")
        # the photo is served to users who may see it, and hidden once removed
        client = APIClient()
        client.force_authenticate(self.paa)
        url = reverse("pwp_spd_photo", args=[photo["id"]])
        response = client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        execute(self.paa, "remove_photo", {"id": photo["id"]})
        self.assertEqual(client.get(url).status_code, 404)

    def test_progress_photos_count_for_their_checkpoint(self):
        self.prepare(working_days=1)
        self.save(1, self.date(5), self.everyone())
        # a longer subproject: day 10, 20 ... 60 of the work
        PwpSpd.objects.filter(pk=self.spd.pk).update(end_date=self.date(5) + datetime.timedelta(days=90))
        self.spd.refresh_from_db()
        from public_works_programs.progress import checkpoints
        rows = checkpoints(self.spd)
        self.assertEqual([row["day"] for row in rows], [10, 20, 30, 40, 50, 60])
        self.assertEqual(rows[0]["due"], str(self.date(5) + datetime.timedelta(days=9)))
        self.assertEqual(self.photo("PROGRESS", taken_on=str(self.date(1)))["checkpoint_day"], None)
        self.photo("PROGRESS", checkpoint_day=20)
        self.assertEqual(checkpoints(self.spd)[1]["status"], "DONE")
        with self.assertRaisesMessage(ValidationError, "photo checkpoints"):
            self.photo("PROGRESS", checkpoint_day=15)

    # --- progress updates --------------------------------------------------------------------------------------

    def test_progress_update_takes_days_and_payments_to_date(self):
        self.worked_and_approved()
        self.roads_with_data_sheet()
        self.spd.refresh_from_db()
        self.spd.details = {"road_length": "4"}
        self.spd.save()
        month = {"spd_id": str(self.spd.pk), "year": self.day.year, "month": self.day.month}
        execute(self.paa, "save_progress", dict(month, progress_percent="40", outputs={"road_length": "1.5"}))
        update = PwpProgressUpdate.objects.get(spd=self.spd)
        self.assertEqual(update.person_days_to_date, 2)
        self.assertEqual(update.amount_paid_to_date, Decimal(0))  # approved, not yet in a payroll
        self.assertEqual(update.outputs, [{"key": "road_length", "label": "Road length", "unit": "km", "planned": "4",
                                           "actual": "1.5"}])
        execute(self.paa, "submit_progress", dict(month))
        with self.assertRaisesMessage(ValidationError, "already submitted"):
            execute(self.paa, "save_progress", dict(month, progress_percent="50"))
        with self.assertRaisesMessage(ValidationError, "current or a past month"):
            execute(self.paa, "save_progress", dict(month, year=self.day.year + 1))
        tab = Query().resolve_pwp_spd(self.info(), spd_id=self.spd.pk)["progress"]
        self.assertEqual(tab["progress"][0]["status"], "SUBMITTED")
        self.assertTrue(tab["has_baseline"])
        self.assertEqual(tab["planned_outputs"][0]["planned"], "4")

    # --- completion and certificates ---------------------------------------------------------------------------

    def test_completion_report_is_reviewed_and_closes_the_subproject(self):
        self.worked_and_approved()
        report = execute(self.paa, "save_completion", {"spd_id": str(self.spd.pk), "outcome": "COMPLETED",
                                                       "completion_date": str(self.date(1))})
        with self.assertRaisesMessage(ValidationError, "committee's sign-off"):
            execute(self.paa, "submit_completion", {"id": report["id"]})
        execute(self.paa, "save_completion", {"spd_id": str(self.spd.pk), "cmc_signoff_by": "Asha",
                                              "cmc_signoff_on": str(self.date(1))})
        with self.assertRaisesMessage(ValidationError, "completion photo"):
            execute(self.paa, "submit_completion", {"id": report["id"]})
        self.photo("COMPLETION")
        execute(self.paa, "submit_completion", {"id": report["id"]})
        self.assertEqual(Query().resolve_pwp_spd(self.info(), spd_id=self.spd.pk)["implementation_status"],
                         "COMPLETION_SUBMITTED")
        listed = Query().resolve_pwp_spds(self.info(), status="COMPLETION_SUBMITTED")
        self.assertEqual(listed["total_count"], 1)
        with self.assertRaisesMessage(ValidationError, "completion report is in review"):
            execute(self.paa, "create_muster", {"spd_id": self.spd.pk, "year": self.day.year - 1, "month": 12})
        execute(self.paa, "paa_completion", {"id": report["id"], "decision": "APPROVED"})
        execute(self.tmu, "tmu_completion", {"id": report["id"], "decision": "APPROVED"})
        self.spd.refresh_from_db()
        self.assertEqual(self.spd.implementation_status, "COMPLETED")
        self.assertEqual(self.spd.completed_on, self.date(1))
        report = PwpCompletionReport.objects.get(pk=report["id"])
        self.assertEqual((report.status, report.total_person_days), ("APPROVED", 2))
        with self.assertRaisesMessage(ValidationError, "closed"):
            self.photo("PROGRESS")

    def test_completion_waits_for_open_muster_rolls_and_not_completed_needs_a_reason(self):
        self.prepare(working_days=1)
        self.photo("BASELINE")
        report = execute(self.paa, "save_completion", {"spd_id": str(self.spd.pk), "outcome": "NOT_COMPLETED",
                                                       "completion_date": str(self.date(1))})
        with self.assertRaisesMessage(ValidationError, "Explain why"):
            execute(self.paa, "submit_completion", {"id": report["id"]})
        execute(self.paa, "save_completion", {"spd_id": str(self.spd.pk), "not_completed_reason": "Floods"})
        with self.assertRaisesMessage(ValidationError, "open muster rolls"):
            execute(self.paa, "submit_completion", {"id": report["id"]})

    def test_certificate_is_numbered_per_paa_printed_and_reissued_after_cancelling(self):
        self.completed()
        paa = self.location.parent.parent
        first = execute(self.tmu, "issue_certificate", {"spd_id": str(self.spd.pk)})
        self.assertEqual(first["number"], f"CSPW/{paa.code}/{datetime.date.today().year}/0001")
        with self.assertRaisesMessage(ValidationError, "already has a certificate"):
            execute(self.tmu, "issue_certificate", {"spd_id": str(self.spd.pk)})
        printed = execute(self.tmu, "print_certificate", {"id": first["id"]})
        self.assertEqual((printed["prints"], printed["subproject"], printed["total_person_days"]),
                         (1, "Road repair", 2))
        self.assertEqual(printed["outputs"], [])
        with self.assertRaisesMessage(ValidationError, "reason"):
            execute(self.tmu, "cancel_certificate", {"id": first["id"]})
        execute(self.tmu, "cancel_certificate", {"id": first["id"], "reason": "Wrong subproject name"})
        with self.assertRaisesMessage(ValidationError, "cancelled"):
            execute(self.tmu, "print_certificate", {"id": first["id"]})
        second = execute(self.tmu, "issue_certificate", {"spd_id": str(self.spd.pk)})
        self.assertTrue(second["number"].endswith("/0002"))
        self.assertEqual(PwpCertificate.objects.filter(spd=self.spd).count(), 2)
        page = Query().resolve_pwp_certificate(self.info(), certificate_id=second["id"])
        self.assertEqual(page["number"], second["number"])
        tab = Query().resolve_pwp_spd(self.info(), spd_id=self.spd.pk)["progress"]
        self.assertEqual(tab["certificate"]["number"], second["number"])
        self.assertEqual(len(tab["cancelled_certificates"]), 1)

    def test_certificate_needs_an_approved_completed_report(self):
        self.worked_and_approved()
        with self.assertRaisesMessage(ValidationError, "approved as completed"):
            execute(self.tmu, "issue_certificate", {"spd_id": str(self.spd.pk)})

    def test_hub_lists_completion_work(self):
        self.completed()
        hub = Query().resolve_pwp_hub(self.info())
        keys = {row["key"]: row["count"] for row in hub["todo"]}
        self.assertEqual(keys.get("certificates"), 1)
        self.assertEqual(hub["subprojects"]["completed"], 1)
