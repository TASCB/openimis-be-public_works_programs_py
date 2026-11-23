import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import graphene
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from core.models import User
from individual.models import Group, Individual, GroupIndividual
from location.test_helpers import create_test_village
from payroll.models import BenefitConsumption, Payroll
from public_works_programs.workflow import execute, pmt_eligible
from public_works_programs.workflow_models import PwpProgramme, PwpWageSettings, PwpWorkingDaySettings, PwpHousehold, PwpSpd, PwpMuster, PwpDailyAttendance
from public_works_programs.schema import Query, Mutation


@override_settings(ROW_SECURITY=False)
class PwpWorkflowTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        from core.test_helpers import create_test_interactive_user
        cls.paa = User.objects.filter(username="admin").first() or create_test_interactive_user(username="admin", password="PwpTest#2026Secure")
        cls.tmu = User.objects.exclude(pk=cls.paa.pk).first() or create_test_interactive_user(username="PwpTestTmu", password="PwpTest#2026Secure")
        cls.location = create_test_village({"code": "PWP-TEST-V"})
        cls.day = datetime.date.today() - datetime.timedelta(days=1)
        from social_protection.models import BenefitPlan
        from contribution_plan.models import PaymentPlan
        from payment_cycle.models import PaymentCycle
        from django.contrib.contenttypes.models import ContentType
        from payroll.payments_registry import PaymentMethodStorage
        cls.benefit_plan = BenefitPlan(code="PWPTEST", name="PWP households", type="GROUP")
        cls.benefit_plan.save(user=cls.paa)
        cls.payment_plan = PaymentPlan(code="PWPTEST", name="PWP payments", calculation=uuid4(), periodicity=1,
            benefit_plan_id=str(cls.benefit_plan.pk), benefit_plan_type=ContentType.objects.get_for_model(BenefitPlan))
        cls.payment_plan.save(user=cls.paa)
        cls.cycle = PaymentCycle(code="PWPTEST", start_date=cls.day.replace(day=1), end_date=cls.day, status="ACTIVE")
        cls.cycle.save(user=cls.paa)
        methods = PaymentMethodStorage.get_all_available_payment_methods()
        cls.payment_method = methods[0]["name"] if methods else "TEST"
        cls.programme = PwpProgramme.objects.create(created_by=cls.paa, benefit_plan=cls.benefit_plan, code="PWP-TEST", name="Roads",
            location=cls.location, start_date=cls.day.replace(day=1), end_date=cls.day,
            pmt_cutoff=Decimal("11.01"))
        PwpWageSettings.objects.create(programme=cls.programme, created_by=cls.paa, daily_wage=3000)
        PwpWorkingDaySettings.objects.create(programme=cls.programme, created_by=cls.paa,
            maximum_monthly_days=20, maximum_total_days=180)
        cls.group = Group(code="PWP-TEST-HH", location=cls.location, json_ext={"pmt_score_household": 12.5})
        cls.group.save(user=cls.paa)
        cls.worker = Individual(first_name="PWP", last_name="Worker", dob=datetime.date(1990, 1, 1),
                                location=cls.location, json_ext={})
        cls.worker.save(user=cls.paa)
        membership = GroupIndividual(group=cls.group, individual=cls.worker, role="HEAD")
        membership.save(user=cls.paa)
        cls.group.refresh_from_db()
        cls.group.json_ext["pmt_score_household"] = 12.5
        cls.group.save(user=cls.paa)

    def setUp(self):
        self.permissions = patch.object(User, "has_perms", return_value=True)
        self.permissions.start()
        self.addCleanup(self.permissions.stop)

    def register(self):
        execute(self.paa, "register_households", {"programme_id": self.programme.pk, "household_ids": [str(self.group.pk)]})
        return PwpHousehold.objects.get(programme=self.programme, household=self.group)

    def capture(self):
        self.register()
        return execute(self.paa, "capture_spd", {"programme_id": self.programme.pk,
            "client_reference": str(uuid4()), "location_id": self.location.pk, "name": "Road repair", "sector": "Roads",
            "budget": "10000", "start_date": self.programme.start_date, "end_date": self.programme.end_date})

    def approved_spd(self):
        result = self.capture()
        execute(self.paa, "paa_spd", {"id": result["id"], "decision": "APPROVED"})
        execute(self.tmu, "tmu_spd", {"id": result["id"], "decision": "APPROVED"})
        return PwpSpd.objects.get(pk=result["id"])

    def muster(self):
        spd = self.approved_spd()
        result = execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})
        return PwpMuster.objects.get(pk=result["id"])

    def attendance(self, muster, **overrides):
        return execute(self.paa, "save_attendance", {"id": muster.pk, "work_date": self.day,
            "entries": [{"enrollment_id": str(PwpHousehold.objects.get().pk), "present": True,
                         "worker_id": str(self.worker.pk)}], **overrides})

    def test_strict_pmt_boundary_and_missing_score(self):
        self.assertFalse(pmt_eligible("11.01", "11.01"))
        self.assertTrue(pmt_eligible("11.0101", "11.01"))
        for invalid in (None, "", "NaN", "Infinity", -1):
            with self.assertRaises(ValidationError):
                pmt_eligible(invalid, "11.01")

    def test_registration_is_idempotent_and_snapshots_score(self):
        self.register(); self.register()
        self.assertEqual(PwpHousehold.objects.count(), 1)
        self.assertEqual(PwpHousehold.objects.get().beneficiary.benefit_plan_id, self.benefit_plan.pk)
        self.assertEqual(PwpHousehold.objects.get().cutoff_used, Decimal("11.01"))

    def test_registration_rejects_equal_cutoff_and_rolls_back(self):
        self.group.json_ext = {"pmt_score_household": 11.01}
        self.group.save(user=self.paa)
        with self.assertRaises(ValidationError):
            self.register()
        self.assertFalse(PwpHousehold.objects.exists())

    def test_candidate_and_registration_use_inclusive_age_limits(self):
        schema = graphene.Schema(query=Query, mutation=Mutation)
        as_of = datetime.date(2026, 11, 20)
        with patch("public_works_programs.workflow.today", return_value=as_of):
            for dob, eligible in (
                (datetime.date(2008, 11, 21), False),
                (datetime.date(2008, 11, 20), True),
                (datetime.date(1960, 11, 21), True),
                (datetime.date(1960, 11, 20), False),
            ):
                with self.subTest(dob=dob):
                    Individual.objects.filter(pk=self.worker.pk).update(dob=dob)
                    response = schema.execute('query($id: UUID) { pwpWorkspace(programmeId: $id) }',
                        variable_values={"id": str(self.programme.pk)}, context_value=SimpleNamespace(user=self.paa))
                    self.assertIsNone(response.errors, response.errors)
                    self.assertEqual(bool(response.data["pwpWorkspace"]["eligible_households"]), eligible)
                    if not eligible:
                        with self.assertRaisesMessage(ValidationError, "member aged 18–65"):
                            self.register()
            Individual.objects.filter(pk=self.worker.pk).update(dob=datetime.date(2008, 11, 20))
            self.register()

    def test_registration_respects_district_allowlist(self):
        district = self.location.parent.parent
        from location.models import Location
        other_district = Location.objects.create(code="PWP-OTHER-D", name="Other district",
            type="D", parent=district.parent, validity_from=self.day)
        self.programme.registration_districts.set([other_district])
        with self.assertRaisesMessage(ValidationError, "must be in the programme area"):
            self.register()
        self.programme.registration_districts.set([district])
        self.register()

    def test_registration_cap_rejects_new_households_and_allows_retries(self):
        self.register()
        other = Group(code="PWP-OTHER-CAP", location=self.location, json_ext={"pmt_score_household": 15})
        other.save(user=self.paa)
        with patch("public_works_programs.workflow.MAX_REGISTERED_HOUSEHOLDS", 1):
            self.register()
            with self.assertRaisesMessage(ValidationError, "can register at most 1 households"):
                execute(self.paa, "register_households",
                    {"programme_id": self.programme.pk, "household_ids": [str(other.pk)]})
        self.assertEqual(self.programme.households.count(), 1)

    def test_unregistered_spd_is_rejected(self):
        with self.assertRaises(ValidationError):
            execute(self.paa, "capture_spd", {"programme_id": self.programme.pk,
                "client_reference": str(uuid4()), "location_id": self.location.pk,
                "start_date": self.programme.start_date, "end_date": self.programme.end_date})

    def test_spd_requires_paa_then_a_different_tmu(self):
        result = self.capture()
        with self.assertRaises(ValidationError):
            execute(self.tmu, "tmu_spd", {"id": result["id"], "decision": "APPROVED"})
        execute(self.paa, "paa_spd", {"id": result["id"], "decision": "APPROVED"})
        with self.assertRaises(ValidationError):
            execute(self.paa, "tmu_spd", {"id": result["id"], "decision": "APPROVED"})
        execute(self.tmu, "tmu_spd", {"id": result["id"], "decision": "APPROVED"})
        self.assertEqual(PwpSpd.objects.get().status, "APPROVED")

    def test_muster_cannot_precede_spd_approval(self):
        result = self.capture()
        with self.assertRaises(ValidationError):
            execute(self.paa, "create_muster", {"spd_id": result["id"], "year": self.day.year, "month": self.day.month})

    def test_retry_same_spd_reference_creates_one_record(self):
        result = self.capture()
        spd = PwpSpd.objects.get()
        retry = execute(self.paa, "capture_spd", {"programme_id": self.programme.pk, "client_reference": str(spd.client_reference)})
        self.assertEqual(retry["id"], result["id"])
        self.assertEqual(PwpSpd.objects.count(), 1)

    def test_attendance_upserts_once_and_rejects_duplicate_household(self):
        muster = self.muster()
        self.attendance(muster); self.attendance(muster)
        self.assertEqual(PwpDailyAttendance.objects.count(), 1)
        entry = {"enrollment_id": str(PwpHousehold.objects.get().pk), "present": True, "worker_id": str(self.worker.pk)}
        with self.assertRaises(ValidationError):
            self.attendance(muster, entries=[entry, entry])

    def test_attendance_rejects_worker_outside_household(self):
        muster = self.muster()
        with self.assertRaises(ValidationError):
            self.attendance(muster, entries=[{"enrollment_id": str(PwpHousehold.objects.get().pk), "present": True, "worker_id": str(uuid4())}])

    def test_future_attendance_is_rejected(self):
        muster = self.muster()
        with self.assertRaises(ValidationError):
            self.attendance(muster, work_date=datetime.date.today() + datetime.timedelta(days=1))

    def test_approved_attendance_is_locked_and_payroll_uses_exact_days(self):
        from payroll.services import PayrollService
        muster = self.muster()
        self.attendance(muster)
        with self.assertRaises(ValidationError):
            execute(self.paa, "generate_payroll", {"id": muster.pk})
        execute(self.paa, "submit_muster", {"id": muster.pk})
        execute(self.paa, "paa_muster", {"id": muster.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_muster", {"id": muster.pk, "decision": "APPROVED"})
        with self.assertRaises(ValidationError):
            self.attendance(muster)
        with patch.object(PayrollService, "create_accept_payroll_task") as task:
            result = execute(self.paa, "generate_payroll", {"id": muster.pk, "payment_plan_id": self.payment_plan.pk,
                "payment_cycle_id": self.cycle.pk, "payment_method": self.payment_method})
            retry = execute(self.paa, "generate_payroll", {"id": muster.pk})
            task.assert_called_once()
        self.assertEqual(result["payroll_id"], retry["payroll_id"])
        payroll = Payroll.objects.get(pk=result["payroll_id"])
        self.assertEqual(payroll.payment_plan_id, self.payment_plan.pk)
        self.assertEqual(payroll.payment_cycle_id, self.cycle.pk)
        self.assertEqual(BenefitConsumption.objects.get(type="PWP").amount, Decimal("3000"))
        with self.assertRaises(ValidationError):
            execute(self.tmu, "tmu_muster", {"id": muster.pk, "decision": "RETURNED", "comment": "Fix"})

    def test_return_requires_comment_and_restarts_paa_review(self):
        result = self.capture()
        with self.assertRaises(ValidationError):
            execute(self.paa, "paa_spd", {"id": result["id"], "decision": "RETURNED"})
        execute(self.paa, "paa_spd", {"id": result["id"], "decision": "RETURNED", "comment": "Correct description"})
        execute(self.paa, "resubmit_spd", {"id": result["id"], "description": "Fixed"})
        self.assertEqual(PwpSpd.objects.get().status, "PAA_REVIEW")

    def test_api_requires_permissions(self):
        with patch.object(User, "has_perms", return_value=False):
            with self.assertRaises(PermissionDenied):
                self.register()

    def test_graphql_workspace_and_capture_contract(self):
        schema = graphene.Schema(query=Query, mutation=Mutation)
        response = schema.execute("{ pwpWorkspace }", context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(response.errors, response.errors)
        self.assertEqual(response.data["pwpWorkspace"]["programmes"][0]["id"], str(self.programme.pk))
        response = schema.execute('mutation { executePwp(action: "unknown", data: {}) { result } }', context_value=SimpleNamespace(user=self.paa))
        self.assertTrue(response.errors)

    def test_native_programme_lookup_returns_only_its_registration_workspace(self):
        schema = graphene.Schema(query=Query)
        query = 'query($plan: UUID!) { pwpWorkspace(benefitPlanId: $plan) }'
        context = SimpleNamespace(user=self.paa)
        response = schema.execute(query, variable_values={"plan": str(self.benefit_plan.pk)}, context_value=context)
        self.assertIsNone(response.errors, response.errors)
        workspace = response.data["pwpWorkspace"]
        self.assertEqual(workspace["programme_id"], str(self.programme.pk))
        self.assertEqual(workspace["registration_limit"], 75_000)
        self.assertEqual([row["id"] for row in workspace["eligible_households"]], [str(self.group.pk)])
        self.assertNotIn("spds", workspace)
        response = schema.execute(query, variable_values={"plan": str(uuid4())}, context_value=context)
        self.assertIsNone(response.errors, response.errors)
        self.assertFalse(response.data["pwpWorkspace"]["programmes"])

    def test_household_cannot_work_at_two_sites_on_same_day(self):
        first = self.muster()
        self.attendance(first)
        second_spd = self.approved_spd()
        second = execute(self.paa, "create_muster", {"spd_id": second_spd.pk, "year": self.day.year, "month": self.day.month})
        with self.assertRaises(ValidationError):
            self.attendance(PwpMuster.objects.get(pk=second["id"]))

    def test_worker_below_18_is_rejected(self):
        muster = self.muster()
        self.worker.dob = self.day.replace(year=self.day.year - 17)
        self.worker.save(user=self.paa)
        with self.assertRaises(ValidationError):
            self.attendance(muster)

    def test_household_total_day_cap_is_enforced(self):
        muster = self.muster()
        self.attendance(muster)
        PwpMuster.objects.filter(pk=muster.pk).update(maximum_total_days=1)
        if self.day.day > 1:
            with self.assertRaises(ValidationError):
                self.attendance(muster, work_date=self.day - datetime.timedelta(days=1))

    def test_location_security_rejects_programme_outside_user_scope(self):
        with override_settings(ROW_SECURITY=True), patch("public_works_programs.workflow.scoped", side_effect=lambda query, user, prefix="location": query.none()):
            with self.assertRaises(PwpProgramme.DoesNotExist):
                self.register()

    def test_workspace_only_offers_registered_worksite_locations(self):
        self.register()
        schema = graphene.Schema(query=Query, mutation=Mutation)
        response = schema.execute('query($id: UUID) { pwpWorkspace(programmeId: $id) }',
            variable_values={"id": str(self.programme.pk)}, context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(response.errors, response.errors)
        self.assertEqual(response.data["pwpWorkspace"]["locations"][0]["id"], str(self.location.pk))

    def test_suspended_native_household_cannot_capture_attendance(self):
        muster = self.muster()
        enrollment = PwpHousehold.objects.get()
        enrollment.beneficiary.status = "SUSPENDED"
        enrollment.beneficiary.save(user=self.paa)
        with self.assertRaises(PwpHousehold.DoesNotExist):
            self.attendance(muster)

    def test_payroll_rejects_payment_plan_for_another_programme(self):
        from contribution_plan.models import PaymentPlan
        muster = self.muster()
        self.attendance(muster)
        execute(self.paa, "submit_muster", {"id": muster.pk})
        execute(self.paa, "paa_muster", {"id": muster.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_muster", {"id": muster.pk, "decision": "APPROVED"})
        with self.assertRaises(PaymentPlan.DoesNotExist):
            execute(self.paa, "generate_payroll", {"id": muster.pk, "payment_plan_id": uuid4(),
                "payment_cycle_id": self.cycle.pk, "payment_method": self.payment_method})
        self.assertFalse(Payroll.objects.filter(name__startswith="PWP Road repair").exists())

    def test_programme_registration_does_not_require_wage_or_days(self):
        # Reuse the benefit plan after removing only the unreferenced test programme.
        PwpWageSettings.objects.all().delete()
        PwpWorkingDaySettings.objects.all().delete()
        self.programme.delete()
        result = execute(self.paa, "create_programme", {"benefit_plan_id": str(self.benefit_plan.pk),
            "code": "NEWPWP", "name": "New programme", "location_id": self.location.pk,
            "pmt_cutoff": "11.01", "start_date": self.day.replace(day=1), "end_date": self.day})
        self.assertTrue(PwpProgramme.objects.filter(pk=result["id"]).exists())
        self.assertFalse(PwpWageSettings.objects.exists())
        self.assertFalse(PwpWorkingDaySettings.objects.exists())

    def test_draft_requires_criteria_before_activation(self):
        PwpProgramme.objects.filter(pk=self.programme.pk).update(
            location=None, pmt_cutoff=None, is_active=False,
        )
        district = self.location.parent.parent
        data = {"programme_id": self.programme.pk, "location_id": district.parent_id, "pmt_cutoff": "11.01"}
        with self.assertRaisesMessage(ValidationError, "at least one eligible PAA or district"):
            execute(self.paa, "configure_programme", data)
        with self.assertRaisesMessage(ValidationError, "inactive"):
            self.register()
        execute(self.paa, "configure_programme", {**data, "registration_district_ids": [district.pk]})
        self.programme.refresh_from_db()
        self.assertTrue(self.programme.is_active)
        self.assertEqual(self.programme.pmt_cutoff, Decimal("11.01"))
        self.assertEqual(list(self.programme.registration_districts.all()), [district])
        self.register()

    def test_native_programme_criteria_changes_apply_to_future_registrations(self):
        self.benefit_plan.json_ext = {"public_works_registration": True}
        self.benefit_plan.save(user=self.paa)
        district = self.location.parent.parent
        self.programme.location = district
        self.programme.save(update_fields=["location"])
        enrollment = self.register()
        execute(self.paa, "update_registration_criteria", {
            "programme_id": self.programme.pk, "location_id": district.pk, "pmt_cutoff": "15",
        })
        self.programme.refresh_from_db()
        self.assertEqual(self.programme.pmt_cutoff, Decimal("15"))
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.cutoff_used, Decimal("11.01"))

    def test_wage_and_working_days_are_saved_independently(self):
        execute(self.paa, "update_wage_settings", {"programme_id": self.programme.pk, "daily_wage": "4500.50"})
        self.assertEqual(PwpWageSettings.objects.get().daily_wage, Decimal("4500.50"))
        self.assertEqual(PwpWorkingDaySettings.objects.get().maximum_monthly_days, 20)
        execute(self.paa, "update_working_day_settings", {"programme_id": self.programme.pk, "maximum_monthly_days": 15, "maximum_total_days": 60})
        self.assertEqual(PwpWorkingDaySettings.objects.get().maximum_monthly_days, 15)
        self.assertEqual(PwpWageSettings.objects.get().daily_wage, Decimal("4500.50"))

    def test_invalid_configuration_is_rejected_without_changing_settings(self):
        for wage in ("0", "-1", "NaN", "100.123"):
            with self.assertRaises(ValidationError):
                execute(self.paa, "update_wage_settings", {"programme_id": self.programme.pk, "daily_wage": wage})
        for monthly, total in ((0, 180), (32, 180), (20, 19), ("1.5", 180), (20, 40000)):
            with self.assertRaises(ValidationError):
                execute(self.paa, "update_working_day_settings", {"programme_id": self.programme.pk, "maximum_monthly_days": monthly, "maximum_total_days": total})
        self.assertEqual(PwpWageSettings.objects.get().daily_wage, Decimal("3000"))
        self.assertEqual(PwpWorkingDaySettings.objects.get().maximum_monthly_days, 20)

    def test_missing_settings_block_muster_creation_but_not_spd_capture(self):
        PwpWageSettings.objects.all().delete()
        spd = self.approved_spd()
        with self.assertRaisesMessage(ValidationError, "A PWP settings administrator must configure"):
            execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})
        execute(self.paa, "update_wage_settings", {"programme_id": self.programme.pk, "daily_wage": "3500"})
        PwpWorkingDaySettings.objects.all().delete()
        with self.assertRaisesMessage(ValidationError, "A PWP settings administrator must configure"):
            execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})

    def test_settings_changes_only_affect_new_musters_and_retries_keep_snapshot(self):
        muster = self.muster()
        execute(self.paa, "update_wage_settings", {"programme_id": self.programme.pk, "daily_wage": "5000"})
        execute(self.paa, "update_working_day_settings", {"programme_id": self.programme.pk, "maximum_monthly_days": 10, "maximum_total_days": 60})
        retry = execute(self.paa, "create_muster", {"spd_id": muster.spd_id, "year": self.day.year, "month": self.day.month})
        muster.refresh_from_db()
        self.assertEqual(str(muster.pk), retry["id"])
        self.assertEqual(muster.daily_wage, Decimal("3000"))
        self.assertEqual(muster.maximum_monthly_days, 20)
        self.assertEqual(muster.maximum_total_days, 180)
        second_spd = self.approved_spd()
        created = execute(self.paa, "create_muster", {"spd_id": second_spd.pk, "year": self.day.year, "month": self.day.month})
        new = PwpMuster.objects.get(pk=created["id"])
        self.assertEqual(new.daily_wage, Decimal("5000"))
        self.assertEqual(new.maximum_monthly_days, 10)
        self.assertEqual(new.maximum_total_days, 60)

    def test_settings_permission_is_separate_from_programme_management(self):
        with patch.object(User, "has_perms", side_effect=lambda rights: rights != ["215013"]):
            with self.assertRaises(PermissionDenied):
                execute(self.paa, "update_wage_settings", {"programme_id": self.programme.pk, "daily_wage": "5000"})
        schema = graphene.Schema(query=Query, mutation=Mutation)
        response = schema.execute('query($id: UUID) { pwpSettings(programmeId: $id) }',
            variable_values={"id": str(self.programme.pk)}, context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(response.errors, response.errors)
        self.assertEqual(response.data["pwpSettings"]["wage_settings"]["daily_wage"], "3000.00")

    def test_settings_migration_preserves_existing_values_and_reverses(self):
        import importlib
        from django.db import connection, transaction
        from django.db.migrations.loader import MigrationLoader
        loader = MigrationLoader(connection)
        old_state = loader.project_state([("public_works_programs", "0003_pwp_administrator_rights")])
        OldProgramme = old_state.apps.get_model("public_works_programs", "PwpProgramme")
        OldSpd = old_state.apps.get_model("public_works_programs", "PwpSpd")
        OldMuster = old_state.apps.get_model("public_works_programs", "PwpMuster")
        migration_class = importlib.import_module("public_works_programs.migrations.0004_decouple_work_settings").Migration
        migration = migration_class("0004_decouple_work_settings", "public_works_programs")
        # Exercise actual migration SQL in a disposable schema, including reverse.
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("CREATE SCHEMA pwp_settings_migration_test")
                cursor.execute("SET LOCAL search_path TO pwp_settings_migration_test, public")
            with connection.schema_editor() as editor:
                for model in (OldProgramme, OldSpd, OldMuster):
                    editor.create_model(model)
            programme = OldProgramme.objects.create(created_by_id=self.paa.pk, benefit_plan_id=self.benefit_plan.pk,
                code="MIGRATE", name="Migration test", location_id=self.location.pk, pmt_cutoff="11.01",
                daily_wage="4567.89", maximum_monthly_days=15, maximum_total_days=90,
                start_date=self.day.replace(day=1), end_date=self.day)
            spd = OldSpd.objects.create(created_by_id=self.paa.pk, programme=programme, name="Old SPD",
                location_id=self.location.pk, sector="Roads", start_date=programme.start_date,
                end_date=self.day, budget="10000", capture_source="WEB")
            muster = OldMuster.objects.create(created_by_id=self.paa.pk, spd=spd, year=self.day.year,
                month=self.day.month, maximum_days=12, daily_wage="4000")
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
                cursor.execute("SET CONSTRAINTS ALL DEFERRED")
            with connection.schema_editor() as editor:
                new_state = migration.apply(old_state.clone(), editor)
            Wage = new_state.apps.get_model("public_works_programs", "PwpWageSettings")
            Days = new_state.apps.get_model("public_works_programs", "PwpWorkingDaySettings")
            NewMuster = new_state.apps.get_model("public_works_programs", "PwpMuster")
            self.assertEqual(Wage.objects.get().daily_wage, Decimal("4567.89"))
            self.assertEqual(Days.objects.get().maximum_total_days, 90)
            migrated = NewMuster.objects.get(pk=muster.pk)
            self.assertEqual(migrated.daily_wage, Decimal("4000"))
            self.assertEqual(migrated.maximum_days, 12)
            self.assertEqual(migrated.maximum_monthly_days, 15)
            self.assertEqual(migrated.maximum_total_days, 90)
            with connection.schema_editor() as editor:
                migration.unapply(old_state, editor)
            restored = OldProgramme.objects.get(pk=programme.pk)
            self.assertEqual(restored.daily_wage, Decimal("4567.89"))
            self.assertEqual(restored.maximum_monthly_days, 15)
            self.assertEqual(restored.maximum_total_days, 90)
            transaction.set_rollback(True)


    def test_programmes_have_independent_settings_shared_by_their_subprojects(self):
        from social_protection.models import BenefitPlan
        first_muster = self.muster()
        plan = BenefitPlan(code="PWP2", name="Another PWP programme", type="GROUP")
        plan.save(user=self.paa)
        other = PwpProgramme.objects.create(created_by=self.paa, benefit_plan=plan, code="PWP2", name="Another programme",
            location=self.location, pmt_cutoff="11.01", start_date=self.programme.start_date, end_date=self.day)
        spd = PwpSpd.objects.create(created_by=self.paa, programme=other, name="Another worksite", location=self.location,
            sector="Roads", start_date=other.start_date, end_date=self.day, budget="10000", capture_source="WEB", status="APPROVED")
        with self.assertRaises(ValidationError):
            execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})
        execute(self.paa, "update_wage_settings", {"programme_id": other.pk, "daily_wage": "5500"})
        execute(self.paa, "update_working_day_settings", {"programme_id": other.pk, "maximum_monthly_days": 12, "maximum_total_days": 60})
        result = execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})
        muster = PwpMuster.objects.get(pk=result["id"])
        self.assertEqual(muster.daily_wage, Decimal("5500"))
        self.assertEqual(muster.maximum_monthly_days, 12)
        self.assertEqual(muster.maximum_total_days, 60)
        first_muster.refresh_from_db()
        self.assertEqual(first_muster.daily_wage, Decimal("3000"))
        self.assertEqual(PwpWageSettings.objects.get(programme=self.programme).daily_wage, Decimal("3000"))
        self.assertEqual(PwpWorkingDaySettings.objects.get(programme=self.programme).maximum_monthly_days, 20)
        sibling = self.approved_spd()
        result = execute(self.paa, "create_muster", {"spd_id": sibling.pk, "year": self.day.year, "month": self.day.month})
        self.assertEqual(PwpMuster.objects.get(pk=result["id"]).daily_wage, Decimal("3000"))

    def test_capture_officer_cannot_read_or_change_programme_settings(self):
        with patch.object(User, "has_perms", side_effect=lambda rights: rights != ["215013"]):
            schema = graphene.Schema(query=Query, mutation=Mutation)
            response = schema.execute('{ pwpSettings }', context_value=SimpleNamespace(user=self.paa))
            self.assertTrue(response.errors)
            with self.assertRaises(PermissionDenied):
                execute(self.paa, "update_working_day_settings", {"programme_id": self.programme.pk,
                    "maximum_monthly_days": 5, "maximum_total_days": 60})

    def test_settings_mutation_requires_a_programme(self):
        schema = graphene.Schema(query=Query, mutation=Mutation)
        response = schema.execute('mutation { executePwp(action: "update_wage_settings", data: {daily_wage: "6000"}) { result } }',
            context_value=SimpleNamespace(user=self.paa))
        self.assertTrue(response.errors)
        self.assertEqual(PwpWageSettings.objects.get(programme=self.programme).daily_wage, Decimal("3000"))

    def test_database_rejects_duplicate_settings_for_the_same_programme(self):
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            PwpWageSettings.objects.create(programme=self.programme, created_by=self.paa, daily_wage="6000")
        with self.assertRaises(IntegrityError), transaction.atomic():
            PwpWorkingDaySettings.objects.create(programme=self.programme, created_by=self.paa,
                maximum_monthly_days=5, maximum_total_days=60)

    def test_settings_administrator_remains_location_scoped(self):
        with patch("public_works_programs.workflow.scoped", side_effect=lambda query, user, prefix="location": query.none()):
            with self.assertRaises(PwpProgramme.DoesNotExist):
                execute(self.paa, "update_wage_settings", {"programme_id": self.programme.pk, "daily_wage": "6000"})
        self.assertEqual(PwpWageSettings.objects.get(programme=self.programme).daily_wage, Decimal("3000"))

    def test_pwp_menu_migration_replaces_placeholder_and_preserves_other_menus(self):
        import importlib
        register = importlib.import_module('public_works_programs.migrations.0006_register_pwp_menu').register_pwp_menu
        original = {'other_setting': 'retained', 'menus': [
            {'id': 'Registry', 'position': 1, 'submenus': [{'id': 'individual.groups', 'position': 1}]},
            {'id': 'PwpMainMenu', 'position': 5, 'submenus': [{'id': 'pwp.register_household', 'position': 1}]},
        ]}
        updated = register(original)
        self.assertEqual(updated['menus'][0], original['menus'][0])
        self.assertEqual(original['menus'][1]['id'], 'PwpMainMenu')
        self.assertEqual(updated['other_setting'], 'retained')
        self.assertEqual(updated['menus'][1]['id'], 'PublicWorksMainMenu')
        self.assertEqual([item['id'] for item in updated['menus'][1]['submenus']],
                         ['publicWorksPrograms.workspace', 'publicWorksPrograms.settings'])
        self.assertEqual(register(updated), updated)
        self.assertEqual(register({'menus': []}), {'menus': []})
