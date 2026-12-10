"""The subproject data sheet (SPDS): financial year, population, contributions, appraisal dates and assets."""
import datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings

import base64
import io
import zipfile

from django.core.files.storage import default_storage

from public_works_programs import spd_attachments, spd_sheet
from public_works_programs.tests import test_pwp_workflow as base
from public_works_programs.tests import test_spd_participants as participants
from public_works_programs.workflow import execute
from public_works_programs.workflow_models import PwpSector, PwpSpd


class SheetCleaningTest(SimpleTestCase):
    def test_financial_years_run_from_july_to_june(self):
        self.assertEqual(spd_sheet.financial_year_of(datetime.date(2026, 7, 1)), "2026/27")
        self.assertEqual(spd_sheet.financial_year_of(datetime.date(2027, 6, 30)), "2026/27")
        self.assertEqual(spd_sheet.financial_year_of(datetime.date(1999, 12, 1)), "1999/00")
        self.assertEqual(spd_sheet.financial_years(datetime.date(2026, 1, 1), datetime.date(2027, 7, 1)),
                         ["2025/26", "2026/27", "2027/28"])
        programme = SimpleNamespace(start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2026, 12, 31))
        self.assertEqual(spd_sheet.clean_financial_year(" 2026/27 ", programme), "2026/27")
        for wrong in ("2026/28", "2026-27", "26/27", ""):
            with self.assertRaisesMessage(ValidationError, "written like 2026/27"):
                spd_sheet.clean_financial_year(wrong, programme)
        with self.assertRaisesMessage(ValidationError, "within the programme"):
            spd_sheet.clean_financial_year("2027/28", programme)

    def test_people_are_whole_numbers_and_beneficiaries_fit_the_population(self):
        people = spd_sheet.clean_people({"population": {"men": "120", "women": 130}, "beneficiaries": {"men": 20}})
        self.assertEqual(people, {"population": {"men": 120, "women": 130}, "beneficiaries": {"men": 20, "women": None},
                                  "cmc": {"men": None, "women": None}})
        for wrong in ("-1", "1.5", "x", True):
            with self.assertRaisesMessage(ValidationError, "whole number"):
                spd_sheet.clean_people({"cmc": {"women": wrong}})
        with self.assertRaisesMessage(ValidationError, "cannot be more than the population (women)"):
            spd_sheet.clean_people({"population": {"women": 5}, "beneficiaries": {"women": 6}})
        with self.assertRaisesMessage(ValidationError, "Unknown population groups"):
            spd_sheet.clean_people({"youth": {}})

    def test_contributions_are_totalled_here(self):
        contributions = spd_sheet.clean_contributions({"items": {
            "foundation_to_roofing": {"tools": "1000", "labour": "500.5", "community": "200"},
            "furniture": {"tools": 100}}, "lga": "99.50"})
        self.assertEqual(contributions["items"]["doors_windows_finishing"],
                         {"tools": "0.00", "labour": "0.00", "community": "0.00"})
        self.assertEqual((contributions["tasaf"], contributions["community"], contributions["lga"], contributions["total"]),
                         ("1600.50", "200.00", "99.50", "1900.00"))
        with self.assertRaisesMessage(ValidationError, "at most two decimals"):
            spd_sheet.clean_contributions({"items": {"furniture": {"labour": "1.005"}}})
        with self.assertRaisesMessage(ValidationError, "at least 0"):
            spd_sheet.clean_contributions({"lga": "-1"})
        with self.assertRaisesMessage(ValidationError, "Unknown costing items"):
            spd_sheet.clean_contributions({"items": {"roof": {}}})

    def test_appraisal_dates_and_assets(self):
        dates = spd_sheet.clean_appraisal({"desk_appraisal": "2026-02-01", "cmc_training_start": "2026-03-01",
                                           "cmc_training_end": "2026-03-05"})
        self.assertEqual(dates["desk_appraisal"], "2026-02-01")
        self.assertIsNone(dates["vc_approval"])
        with self.assertRaisesMessage(ValidationError, "cannot end before it starts"):
            spd_sheet.clean_appraisal({"cmc_training_start": "2026-03-05", "cmc_training_end": "2026-03-01"})
        with self.assertRaisesMessage(ValidationError, "must be a date"):
            spd_sheet.clean_appraisal({"field_appraisal": "05/03/2026"})
        assets = spd_sheet.clean_assets([{"name": " Classroom ", "planned": "2", "created": ""},
                                         {"name": "Road", "planned": "1.50"}])
        self.assertEqual(assets, [{"name": "Classroom", "unit": "", "planned": "2", "created": None},
                                  {"name": "Road", "unit": "", "planned": "1.5", "created": None}])
        road = spd_sheet.clean_assets([{"name": "road", "planned": 3}], [{"name": "Road", "unit": "km"}])
        self.assertEqual((road[0]["name"], road[0]["unit"]), ("road", "km"))
        with self.assertRaisesMessage(ValidationError, "not one of the sector's assets"):
            spd_sheet.clean_assets([{"name": "Bridge"}], [{"name": "Classroom", "unit": ""}])
        with self.assertRaisesMessage(ValidationError, "listed twice"):
            spd_sheet.clean_assets([{"name": "Road"}, {"name": "road"}])
        self.assertEqual(spd_sheet.clean_sector_assets([" Classroom", "", {"name": "Road ", "unit": " km"}]),
                         [{"name": "Classroom", "unit": ""}, {"name": "Road", "unit": "km"}])
        with self.assertRaisesMessage(ValidationError, "needs a name"):
            spd_sheet.clean_sector_assets([{"name": " ", "unit": "km"}])
        with self.assertRaisesMessage(ValidationError, "listed twice"):
            spd_sheet.clean_sector_assets(["Latrine", "latrine"])
        with self.assertRaisesMessage(ValidationError, "Asset 1 needs a name"):
            spd_sheet.clean_assets([{"planned": 1}])
        with self.assertRaisesMessage(ValidationError, "at least 0"):
            spd_sheet.clean_assets([{"name": "Road", "created": "-2"}])


@override_settings(ROW_SECURITY=False)
class SpdSheetCaptureTest(TestCase):
    setUpTestData = base.PwpWorkflowTest.__dict__["setUpTestData"]
    register = base.PwpWorkflowTest.register
    graphql = participants.SpdParticipantTest.graphql

    def setUp(self):
        base.PwpWorkflowTest.setUp(self)
        PwpSector.objects.filter(name="Roads").update(json_ext={"assets": [{"name": "Classroom", "unit": ""},
                                                                      {"name": "Culvert", "unit": "number"}]})

    def capture(self, **overrides):
        self.register()
        data = {"programme_id": self.programme.pk, "client_reference": str(uuid4()), "location_id": self.location.pk,
                "name": "Classroom", "sector": "Roads", "budget": "10000",
                "start_date": self.programme.start_date, "end_date": self.programme.end_date, **overrides}
        return PwpSpd.objects.get(pk=execute(self.paa, "capture_spd", data)["id"])

    def test_the_budget_is_the_total_contribution_and_the_year_defaults_to_the_start(self):
        spd = self.capture()
        self.assertEqual(spd_sheet.financial_year(spd), spd_sheet.financial_year_of(self.programme.start_date))
        self.assertEqual(spd_sheet.sheet_of(spd), {})
        year = spd_sheet.financial_years(self.programme.start_date, self.programme.end_date)[-1]
        spd = self.capture(financial_year=year, budget="", sheet={
            "people": {"population": {"men": 10, "women": 12}},
            "contributions": {"items": {"furniture": {"tools": "300", "community": "50"}}, "lga": "25"},
            "assets": [{"name": "Classroom", "planned": 1}]})
        self.assertEqual((spd_sheet.financial_year(spd), spd.budget), (year, Decimal("375.00")))
        self.assertEqual(spd_sheet.sheet_of(spd)["people"]["population"], {"men": 10, "women": 12})
        with self.assertRaisesMessage(ValidationError, "within the programme"):
            self.capture(financial_year="1990/91")
        with self.assertRaisesMessage(ValidationError, "Unknown data sheet sections"):
            self.capture(sheet={"photos": []})

    def test_an_edit_replaces_only_the_sections_it_sends(self):
        spd = self.capture(sheet={"people": {"cmc": {"men": 3, "women": 4}}})
        execute(self.paa, "update_spd", {"id": spd.pk, "sheet": {
            "appraisal": {"desk_appraisal": "2026-02-01"},
            "contributions": {"items": {"furniture": {"labour": "40"}}}}})
        spd.refresh_from_db()
        self.assertEqual(spd_sheet.sheet_of(spd)["people"]["cmc"], {"men": 3, "women": 4})
        self.assertEqual(spd_sheet.sheet_of(spd)["appraisal"]["desk_appraisal"], "2026-02-01")
        self.assertEqual(spd.budget, Decimal("40.00"))
        execute(self.paa, "update_spd", {"id": spd.pk, "budget": "500"})
        spd.refresh_from_db()
        self.assertEqual(spd.budget, Decimal("500"))

    def test_locations_carry_their_path_and_the_programme_financial_years(self):
        self.register()
        result = self.graphql('query($p: UUID!) { pwpSpdLocations(programmeId: $p) }',
                              p=str(self.programme.pk))["pwpSpdLocations"]
        self.assertEqual(result["financial_years"],
                         spd_sheet.financial_years(self.programme.start_date, self.programme.end_date))
        place = result["locations"][0]
        self.assertEqual(place["path"][-1]["id"], place["id"])
        detail = self.graphql('query($id: UUID!) { pwpSpd(spdId: $id) }', id=str(self.capture().pk))["pwpSpd"]
        self.assertEqual(detail["sheet"], {})
        self.assertTrue(detail["financial_year"])

    def test_assets_come_from_the_sector_and_stay_after_its_list_changes(self):
        with self.assertRaisesMessage(ValidationError, "not one of the sector's assets"):
            self.capture(sheet={"assets": [{"name": "Bridge", "planned": 1}]})
        spd = self.capture(sheet={"assets": [{"name": "culvert", "planned": 2}]})
        self.assertEqual(spd_sheet.sheet_of(spd)["assets"][0]["unit"], "number")
        PwpSector.objects.filter(name="Roads").update(json_ext={"assets": ["Classroom"]})
        execute(self.paa, "update_spd", {"id": spd.pk, "sheet": {"assets": [{"name": "culvert", "planned": 3}]}})
        spd.refresh_from_db()
        self.assertEqual(spd_sheet.sheet_of(spd)["assets"][0], {"name": "culvert", "unit": "number", "planned": "3",
                                                                "created": None})

    def upload(self, spd, raw, category="community_approval", name="minutes.pdf"):
        return execute(self.paa, "upload_spd_attachment", {
            "spd_id": spd.pk, "category": category, "file_name": name,
            "content": "data:application/octet-stream;base64," + base64.b64encode(raw).decode()})

    def test_attachments_are_checked_by_content_and_closed_once_approved(self):
        spd = self.capture()
        docx = io.BytesIO()
        with zipfile.ZipFile(docx, "w") as archive:
            archive.writestr("word/document.xml", "<w:document/>")
        pdf = self.upload(spd, b"%PDF-1.4 minutes", name="C:\\minutes.pdf")
        self.upload(spd, docx.getvalue(), "technical_costing", "boq.docx")
        self.upload(spd, b"\x89PNG\r\n\x1a\n....", "site_photographs", "site.png")
        with self.assertRaisesMessage(ValidationError, "takes JPG, JPEG, PNG files"):
            self.upload(spd, b"%PDF-1.4", "site_photographs")
        with self.assertRaisesMessage(ValidationError, "takes PDF, DOC, DOCX files"):
            self.upload(spd, b"MZ executable", "approval_letters", "letter.pdf")
        with self.assertRaisesMessage(ValidationError, "5 MB or smaller"):
            self.upload(spd, b"%PDF-" + b"0" * spd_attachments.MAX_BYTES)
        spd.refresh_from_db()
        stored = spd_attachments.find(spd, pdf["id"])
        self.assertEqual((stored["file_name"], stored["mime_type"]), ("minutes.pdf", "application/pdf"))
        self.assertTrue(default_storage.exists(stored["file_path"]))
        detail = self.graphql('query($id: UUID!) { pwpSpd(spdId: $id) }', id=str(spd.pk))["pwpSpd"]
        counts = {row["key"]: len(row["files"]) for row in detail["attachments"]}
        self.assertEqual((counts["community_approval"], counts["technical_costing"], counts["site_photographs"]), (1, 1, 1))
        execute(self.paa, "remove_spd_attachment", {"spd_id": spd.pk, "id": pdf["id"]})
        spd.refresh_from_db()
        self.assertIsNone(spd_attachments.find(spd, pdf["id"]))
        self.assertTrue(next(row for row in spd_attachments.records(spd) if row["id"] == pdf["id"])["removed"])
        execute(self.paa, "paa_spd", {"id": spd.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_spd", {"id": spd.pk, "decision": "APPROVED"})
        with self.assertRaisesMessage(ValidationError, "can no longer change"):
            self.upload(spd, b"%PDF-1.4 late")

    def test_a_sector_proposal_carries_its_assets(self):
        sector = PwpSector.objects.get(name="Roads")
        change = execute(self.paa, "propose_sector", {"id": str(sector.pk), "code": sector.code, "name": sector.name,
                                                      "assets": [{"name": "Culvert", "unit": "number"}, "Drift"]})
        execute(self.tmu, "review_sector_change", {"id": change["id"], "decision": "APPROVED"})
        sector.refresh_from_db()
        self.assertEqual(spd_sheet.sector_assets(sector), [{"name": "Culvert", "unit": "number"},
                                                           {"name": "Drift", "unit": ""}])
