"""CMCs and LSPs (SRS FR 3.1.5, 3.1.9-3.1.13): registration, review, attendance on muster days and payment."""
import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from individual.models import Individual

from core.models import User
from public_works_programs.schema import Query
from public_works_programs.tests import test_muster_days as days
from public_works_programs.workflow import execute
from public_works_programs.workflow_models import (PwpCmc, PwpCmcMember, PwpLsp, PwpMuster, PwpMusterDay,
                                                   PwpPayrollBatch, PwpStaffAttendance)


@override_settings(ROW_SECURITY=False)
class CmcLspTest(TestCase):
    setUpTestData = days.MusterDayTest.__dict__["setUpTestData"]
    setUp = days.MusterDayTest.setUp
    register = days.MusterDayTest.register
    prepare = days.MusterDayTest.prepare
    person = days.MusterDayTest.person
    date = days.MusterDayTest.date
    save = days.MusterDayTest.save
    present = days.MusterDayTest.present
    everyone = days.MusterDayTest.everyone

    def new_person(self, first, gender="F"):
        return {"first_name": first, "last_name": "Staff", "dob": "1985-03-04", "gender": gender}

    def committee(self, submit=True, approve=True):
        result = execute(self.paa, "save_cmc", {"spd_id": str(self.spd.pk), "name": "Road CMC", "formed_on": str(self.date(5)),
                                                "members": [dict(self.new_person("Chair"), position="CHAIR", phone="0711"),
                                                            dict(self.new_person("Clerk", "M"), position="SECRETARY")]})
        cmc = PwpCmc.objects.get(pk=result["id"])
        if submit:
            execute(self.paa, "submit_cmc", {"id": str(cmc.pk)})
        if approve:
            execute(self.paa, "paa_cmc", {"id": str(cmc.pk), "decision": "APPROVED"})
            execute(self.tmu, "tmu_cmc", {"id": str(cmc.pk), "decision": "APPROVED"})
        cmc.refresh_from_db()
        return cmc

    def provider(self, phone="0755000111", nin="NIN-1", user=None):
        data = dict(self.new_person("Provider", "M"), phone=phone, nin=nin, skill="Mason", location_id=self.location.pk)
        if user is not None:
            data["user_id"] = user.pk
        lsp = PwpLsp.objects.get(pk=execute(self.paa, "save_lsp", data)["id"])
        execute(self.paa, "assign_lsp", {"lsp_id": str(lsp.pk), "spd_id": str(self.spd.pk)})
        return lsp

    def staff(self, *people, present=True):
        return [{"individual_id": str(person.pk), "present": present} for person in people]

    def test_committee_is_registered_reviewed_and_listed(self):
        self.prepare()
        cmc = self.committee(submit=False, approve=False)
        self.assertEqual(cmc.status, "DRAFT")
        self.assertEqual(cmc.members.filter(is_active=True).count(), 2)
        with self.assertRaisesMessage(ValidationError, "only one chair"):
            execute(self.paa, "save_cmc", {"id": str(cmc.pk), "members": [
                dict(self.new_person("A"), position="CHAIR"), dict(self.new_person("B"), position="CHAIR")]})
        execute(self.paa, "submit_cmc", {"id": str(cmc.pk)})
        cmc.refresh_from_db()
        self.assertEqual(cmc.status, "IN_REVIEW")
        with self.assertRaisesMessage(ValidationError, "in review or approved"):
            execute(self.paa, "save_cmc", {"id": str(cmc.pk), "name": "Changed"})
        execute(self.paa, "paa_cmc", {"id": str(cmc.pk), "decision": "APPROVED"})
        execute(self.tmu, "tmu_cmc", {"id": str(cmc.pk), "decision": "APPROVED"})
        cmc.refresh_from_db()
        self.assertEqual(cmc.status, "APPROVED")
        info = SimpleNamespace(context=SimpleNamespace(user=self.paa))
        listed = Query().resolve_pwp_cmcs(info, location_id=self.location.pk)
        self.assertEqual(listed["total_count"], 1)
        self.assertEqual(listed["cmcs"][0]["member_count"], 2)
        spd = Query().resolve_pwp_spd(info, spd_id=self.spd.pk)
        self.assertEqual(spd["cmc"]["name"], "Road CMC")
        self.assertEqual(spd["cmc_review"]["status"], "APPROVED")
        self.assertIn("staff_cmc_register", spd["permissions"])

    def test_committees_page_lists_subprojects_still_without_one(self):
        self.prepare()
        info = SimpleNamespace(context=SimpleNamespace(user=self.paa))
        listed = Query().resolve_pwp_cmcs(info, location_id=self.location.pk, status="NONE")
        self.assertEqual((listed["total_count"], listed["counts"]["NONE"]), (1, 1))
        self.assertEqual(listed["cmcs"][0]["spd"]["id"], str(self.spd.pk))
        self.committee(submit=True, approve=False)
        listed = Query().resolve_pwp_cmcs(info, location_id=self.location.pk)
        self.assertEqual(listed["counts"], {"IN_REVIEW": 1, "NONE": 0})
        self.assertEqual(listed["cmcs"][0]["programme"]["code"], self.programme.code)
        self.assertEqual(listed["cmcs"][0]["review"]["current"]["code"], "PAA")
        self.assertNotIn("members", listed["cmcs"][0])

    def test_committee_needs_an_approved_subproject_and_a_chair(self):
        self.prepare()
        self.spd.status = "RETURNED"
        self.spd.save()
        with self.assertRaisesMessage(ValidationError, "once the subproject is approved"):
            execute(self.paa, "save_cmc", {"spd_id": str(self.spd.pk), "members": []})
        self.spd.status = "APPROVED"
        self.spd.save()
        cmc = execute(self.paa, "save_cmc", {"spd_id": str(self.spd.pk), "members": [
            dict(self.new_person("Only"), position="MEMBER")]})
        with self.assertRaisesMessage(ValidationError, "chair"):
            execute(self.paa, "submit_cmc", {"id": cmc["id"]})

    def test_lsp_duplicates_are_refused_and_assignment_stays_in_the_paa(self):
        self.prepare()
        self.provider()
        with self.assertRaisesMessage(ValidationError, "NIN NIN-1"):
            execute(self.paa, "save_lsp", dict(self.new_person("Other"), phone="0700", nin="NIN-1",
                                               location_id=self.location.pk))
        with self.assertRaisesMessage(ValidationError, "Phone 0755000111"):
            execute(self.paa, "save_lsp", dict(self.new_person("Other"), phone="0755000111", nin="NIN-2",
                                               location_id=self.location.pk))
        info = SimpleNamespace(context=SimpleNamespace(user=self.paa))
        lsps = Query().resolve_pwp_lsps(info, spd_id=self.spd.pk)
        self.assertEqual(lsps["total_count"], 1)
        self.assertEqual(lsps["lsps"][0]["skill"], "Mason")

    def test_staff_are_recorded_on_the_muster_day_and_every_one_is_needed_to_complete_it(self):
        self.prepare(working_days=1)
        cmc = self.committee()
        lsp = self.provider()
        chair, secretary = [m.individual for m in cmc.members.order_by("position")]
        with self.assertRaisesMessage(ValidationError, "Record every committee member and LSP"):
            execute(self.paa, "save_attendance", {"id": self.muster.pk, "day_number": 1, "work_date": self.date(1),
                                                  "entries": self.everyone(), "complete": True,
                                                  "staff_entries": self.staff(chair)})
        execute(self.paa, "save_attendance", {"id": self.muster.pk, "day_number": 1, "work_date": self.date(1),
                                              "entries": self.everyone(), "complete": True,
                                              "staff_entries": self.staff(chair, secretary, lsp.individual)})
        self.assertEqual(PwpStaffAttendance.objects.filter(muster=self.muster, present=True).count(), 3)
        info = SimpleNamespace(context=SimpleNamespace(user=self.paa))
        muster = Query().resolve_pwp_muster(info, muster_id=self.muster.pk)
        self.assertEqual({row["kind"] for row in muster["staff"]["people"]}, {"CMC", "LSP"})
        self.assertEqual(muster["staff"]["totals"]["CMC"]["present_days"], 2)

    def test_unknown_or_double_booked_staff_are_refused(self):
        self.prepare(working_days=1)
        self.committee()
        stranger = Individual(first_name="Not", last_name="Listed", dob=datetime.date(1980, 1, 1), json_ext={})
        stranger.save(user=self.paa)
        with self.assertRaisesMessage(ValidationError, "approved committee"):
            execute(self.paa, "save_attendance", {"id": self.muster.pk, "day_number": 1, "work_date": self.date(1),
                                                  "entries": self.everyone(), "complete": False,
                                                  "staff_entries": self.staff(stranger)})

    def test_lsp_account_records_only_assigned_subprojects(self):
        self.prepare(working_days=1)
        from core.test_helpers import create_test_interactive_user
        account = create_test_interactive_user(username="PwpLspAccount", password="PwpTest#2026Secure")
        lsp = self.provider(user=account)
        rights = {"215014", "215001"}
        with patch.object(User, "has_perms", lambda user, perms: set(perms) <= rights if user.pk == account.pk else True):
            execute(account, "save_attendance", {"id": self.muster.pk, "day_number": 1, "work_date": self.date(1),
                                                 "entries": self.everyone(), "complete": False,
                                                 "staff_entries": self.staff(lsp.individual)})
            self.assertEqual(PwpMusterDay.objects.get(muster=self.muster).lsp_id, lsp.pk)
            lsp.assignments.all().delete()
            with self.assertRaises(PermissionDenied):
                execute(account, "save_attendance", {"id": self.muster.pk, "day_number": 1, "work_date": self.date(1),
                                                     "entries": self.everyone(), "complete": False})
            with self.assertRaises(PermissionDenied):
                execute(account, "create_muster", {"spd_id": self.spd.pk, "year": 2020, "month": 1})

    def test_payroll_pays_committee_and_lsps_at_their_rates(self):
        execute(self.paa, "save_staff_rate", {"programme_id": str(self.programme.pk), "kind": "CMC",
                                              "effective_from": self.day.strftime("%Y-%m"), "daily_rate": "2000"})
        execute(self.paa, "save_staff_rate", {"programme_id": str(self.programme.pk), "kind": "LSP",
                                              "effective_from": self.day.strftime("%Y-%m"), "daily_rate": "5000"})
        self.prepare(working_days=1)
        self.assertEqual(self.muster.cmc_daily_wage, Decimal("2000"))
        info = SimpleNamespace(context=SimpleNamespace(user=self.paa))
        settings = Query().resolve_pwp_programme_settings(info)["programmes"]
        self.assertEqual(sorted(r["kind"] for r in next(p for p in settings if p["id"] == str(self.programme.pk))["staff_rates"]),
                         ["CMC", "LSP"])
        cmc = self.committee()
        lsp = self.provider()
        people = [m.individual for m in cmc.members.all()] + [lsp.individual]
        execute(self.paa, "save_attendance", {"id": self.muster.pk, "day_number": 1, "work_date": self.date(1),
                                              "entries": self.everyone(), "complete": True,
                                              "staff_entries": self.staff(*people)})
        execute(self.paa, "submit_muster", {"id": self.muster.pk})
        execute(self.paa, "paa_muster", {"id": self.muster.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_muster", {"id": self.muster.pk, "decision": "APPROVED"})
        result = execute(self.paa, "generate_month_payroll", {
            "programme_id": self.programme.pk, "year": self.day.year, "month": self.day.month,
            "payment_plan_id": self.payment_plan.pk, "payment_cycle_id": self.cycle.pk, "payment_method": self.payment_method})
        self.assertEqual(result["breakdown"]["CMC"], {"payees": 2, "days": 2, "amount": "4000.00"})
        self.assertEqual(result["breakdown"]["LSP"], {"payees": 1, "days": 1, "amount": "5000.00"})
        batch = PwpPayrollBatch.objects.get(pk=result["id"])
        # two households at 3000 + committee 4000 + LSP 5000
        self.assertEqual(batch.amount, Decimal("15000"))
        from payroll.models import BenefitConsumption
        types = sorted(b.json_ext["payee_type"] for b in BenefitConsumption.objects.filter(
            payrollbenefitconsumption__payroll_id=result["payroll_id"]))
        self.assertEqual(types, ["BENEFICIARY", "BENEFICIARY", "CMC", "CMC", "LSP"])

    def test_staff_without_a_rate_block_payroll(self):
        self.prepare(working_days=1)
        cmc = self.committee()
        people = [m.individual for m in cmc.members.all()]
        execute(self.paa, "save_attendance", {"id": self.muster.pk, "day_number": 1, "work_date": self.date(1),
                                              "entries": self.everyone(), "complete": True,
                                              "staff_entries": self.staff(*people)})
        execute(self.paa, "submit_muster", {"id": self.muster.pk})
        execute(self.paa, "paa_muster", {"id": self.muster.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_muster", {"id": self.muster.pk, "decision": "APPROVED"})
        with self.assertRaisesMessage(ValidationError, "CMC daily rate"):
            execute(self.paa, "generate_month_payroll", {
                "programme_id": self.programme.pk, "year": self.day.year, "month": self.day.month,
                "payment_plan_id": self.payment_plan.pk, "payment_cycle_id": self.cycle.pk,
                "payment_method": self.payment_method})

    def test_reopening_an_approved_committee_waits_for_open_musters(self):
        self.prepare(working_days=1)
        cmc = self.committee()
        people = [m.individual for m in cmc.members.all()]
        execute(self.paa, "save_attendance", {"id": self.muster.pk, "day_number": 1, "work_date": self.date(1),
                                              "entries": self.everyone(), "complete": True,
                                              "staff_entries": self.staff(*people)})
        with self.assertRaisesMessage(ValidationError, "muster roll in progress"):
            execute(self.paa, "reopen_cmc", {"id": str(cmc.pk)})
        PwpStaffAttendance.objects.all().delete()
        execute(self.paa, "reopen_cmc", {"id": str(cmc.pk)})
        cmc.refresh_from_db()
        self.assertEqual(cmc.status, "DRAFT")
        self.assertFalse(PwpCmcMember.objects.filter(cmc=cmc, is_active=False).exists())

