"""CS-PW reports (RPT-01 to RPT-11, FR 3.1.3, 3.1.15, 3.1.16) and their Excel export."""
import io
from decimal import Decimal
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from public_works_programs import reports
from public_works_programs.schema import Query
from public_works_programs.tests import test_cmc_lsp as staff
from public_works_programs.tests import test_progress as progress
from public_works_programs.workflow import execute


@override_settings(ROW_SECURITY=False, MEDIA_ROOT=progress.MEDIA)
class ReportsTest(TestCase):
    setUpTestData = progress.ProgressTest.__dict__["setUpTestData"]
    setUp = progress.ProgressTest.setUp
    info = progress.ProgressTest.info
    photo = progress.ProgressTest.photo
    worked_and_approved = progress.ProgressTest.worked_and_approved
    completed = progress.ProgressTest.completed
    register = progress.ProgressTest.register
    prepare = progress.ProgressTest.prepare
    person = progress.ProgressTest.person
    date = progress.ProgressTest.date
    save = progress.ProgressTest.save
    present = progress.ProgressTest.present
    everyone = progress.ProgressTest.everyone
    new_person = staff.CmcLspTest.new_person
    committee = staff.CmcLspTest.committee

    def month(self, **extra):
        return dict({"year": self.day.year, "month": self.day.month}, **extra)

    def run_report(self, code, **filters):
        return Query().resolve_pwp_report(self.info(), code=code, filters=filters)

    def test_catalogue_lists_every_srs_report(self):
        listed = Query().resolve_pwp_reports(self.info())["reports"]
        refs = " ".join(report["srs"] for report in listed)
        for number in range(1, 12):
            self.assertIn(f"RPT-{number:02d}", refs)
        self.assertIn("FR 3.1.3", refs)
        self.assertIn("FR 3.1.16", refs)
        with self.assertRaisesMessage(ValidationError, "Choose the month"):
            self.run_report("PAA_PAYMENTS")

    def test_enrolled_list_shows_participants_committee_and_targeting(self):
        self.prepare(working_days=1)
        self.committee()
        result = self.run_report("ENROLLED", location_id=self.location.pk)
        roles = sorted(row["role"] for row in result["rows"])
        self.assertEqual(roles, ["BENEFICIARY", "BENEFICIARY", "BENEFICIARY", "CMC_CHAIR", "CMC_SECRETARY"])
        self.assertEqual({row["targeting"] for row in result["rows"] if row["role"] == "BENEFICIARY"}, {"PCT_TARGETED"})
        self.assertEqual(result["totals"]["people"], 5)
        self.assertEqual(result["rows"][0]["village"], self.location.name)

    def test_muster_and_payment_reports_agree(self):
        self.worked_and_approved()
        summary = self.run_report("MUSTER_SUMMARY", **self.month())
        self.assertEqual((summary["totals"]["approved"], summary["totals"]["present_days"]), (1, 2))
        detail = self.run_report("MUSTER_DETAIL", **self.month())
        self.assertEqual(detail["rows"][0]["payroll"], "AWAITING_PAYROLL")
        schedule = self.run_report("PAYMENT_SCHEDULE", **self.month())
        self.assertEqual(len(schedule["rows"]), 2)
        self.assertEqual(Decimal(str(schedule["totals"]["amount"])), Decimal("6000"))
        self.assertEqual({row["payee"] for row in schedule["rows"]}, {"PWP Worker", "Neighbour Member"})
        paa = self.run_report("PAA_PAYMENTS", **self.month())
        self.assertEqual(Decimal(paa["rows"][0]["total"]), Decimal("6000"))
        self.assertEqual(paa["rows"][0]["households"], 2)
        village = self.run_report("VILLAGE_PAYMENTS", **self.month())
        self.assertEqual(village["rows"][0]["village"], self.location.name)
        gender = self.run_report("GENDER", **self.month())
        self.assertEqual((gender["totals"]["total"], gender["totals"]["days"]), (2, 2))
        monthly = self.run_report("MONTHLY_PAYMENTS", **self.month())
        self.assertEqual(monthly["totals"]["musters_awaiting_payroll"], 1)

    def test_progress_completion_and_certificate_reports(self):
        self.completed()
        execute(self.tmu, "issue_certificate", {"spd_id": str(self.spd.pk)})
        progress_rows = self.run_report("PROGRESS")["rows"]
        self.assertEqual((progress_rows[0]["implementation"], progress_rows[0]["baseline"]), ("COMPLETED", "YES"))
        completion = self.run_report("COMPLETION")
        self.assertEqual(completion["summary"]["rows"][0]["completed"], 1)
        certificates = self.run_report("CERTIFICATES")
        self.assertEqual(certificates["totals"], {"issued": 1, "cancelled": 0})
        subprojects = self.run_report("SUBPROJECTS", sector_id=str(self.sector.pk))
        self.assertEqual(subprojects["summary"]["rows"][0]["subprojects"], 1)

    def test_excel_export(self):
        self.worked_and_approved()
        client = APIClient()
        client.force_authenticate(self.paa)
        url = reverse("pwp_report_xlsx", args=["PAA_PAYMENTS"])
        response = client.get(url, self.month())
        self.assertEqual(response.status_code, 200)
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(response.content))
        sheet = book.active
        self.assertEqual(sheet["A1"].value, "PAA payment report")
        self.assertEqual(sheet["A4"].value, "Region")
        self.assertEqual(client.get(url).status_code, 400)
        self.assertIn("6000", str([cell.value for cell in sheet[5]]))

    def test_reports_module_names_every_function(self):
        self.assertEqual(set(reports.REPORTS), {r["code"] for r in reports.catalogue()})
