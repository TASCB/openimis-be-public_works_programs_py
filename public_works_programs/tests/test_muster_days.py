"""Muster rolls recorded day by day: in order, every household on a completed day, limits per member."""
import datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import graphene
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from individual.models import Group, GroupIndividual, Individual

from public_works_programs.schema import Mutation, Query
from public_works_programs.tests import test_pwp_workflow as base
from public_works_programs.workflow import execute
from public_works_programs.workflow_models import (PwpDailyAttendance, PwpHousehold, PwpMuster, PwpMusterDay,
                                                   PwpParticipant, PwpParticipantList, PwpSpd)


@override_settings(ROW_SECURITY=False)
class MusterDayTest(TestCase):
    setUpTestData = base.PwpWorkflowTest.__dict__["setUpTestData"]
    setUp = base.PwpWorkflowTest.setUp
    register = base.PwpWorkflowTest.register

    def prepare(self, working_days=3):
        """Two programme households, both on an approved list: the fixture head, and a second household's member;
        the fixture household also lists a son."""
        self.register()
        self.son = self.person("Son", self.group, "SON")
        other = Group(code="PWP-TEST-HH2", location=self.location, json_ext={"pmt_score_household": 14})
        other.save(user=self.paa)
        self.neighbour = self.person("Neighbour", other, "HEAD")
        other.refresh_from_db()
        other.json_ext = {**(other.json_ext or {}), "pmt_score_household": 14}
        other.save(user=self.paa)
        execute(self.paa, "register_households", {"programme_id": self.programme.pk, "household_ids": [str(other.pk)]})
        result = execute(self.paa, "capture_spd", {"programme_id": self.programme.pk, "client_reference": str(uuid4()),
            "location_id": self.location.pk, "name": "Road repair", "sector": "Roads", "budget": "1",
            "start_date": self.programme.start_date, "end_date": self.programme.end_date})
        execute(self.paa, "paa_spd", {"id": result["id"], "decision": "APPROVED"})
        execute(self.tmu, "tmu_spd", {"id": result["id"], "decision": "APPROVED"})
        self.spd = PwpSpd.objects.get(pk=result["id"])
        self.first = PwpHousehold.objects.get(household=self.group)
        self.second = PwpHousehold.objects.get(household=other)
        participant_list = PwpParticipantList.objects.create(created_by=self.paa, spd=self.spd, status="APPROVED")
        for enrollment, person in ((self.first, self.worker), (self.first, self.son), (self.second, self.neighbour)):
            PwpParticipant.objects.create(created_by=self.paa, participant_list=participant_list,
                                          enrollment=enrollment, individual=person)
        created = execute(self.paa, "create_muster", {"spd_id": self.spd.pk, "year": self.day.year,
                                                      "month": self.day.month, "working_days": working_days})
        self.muster = PwpMuster.objects.get(pk=created["id"])
        return self.muster

    def person(self, name, group, role):
        person = Individual(first_name=name, last_name="Member", dob=datetime.date(1990, 5, 5), location=self.location,
                            json_ext={})
        person.save(user=self.paa)
        GroupIndividual(group=group, individual=person, role=role).save(user=self.paa)
        return person

    def date(self, back):
        return self.day - datetime.timedelta(days=back)

    def save(self, number, work_date, entries, complete=True):
        return execute(self.paa, "save_attendance", {"id": self.muster.pk, "day_number": number, "work_date": work_date,
                                                     "entries": entries, "complete": complete})

    def present(self, enrollment, person, remarks=""):
        return {"enrollment_id": str(enrollment.pk), "present": True, "worker_id": str(person.pk), "remarks": remarks}

    def absent(self, enrollment):
        return {"enrollment_id": str(enrollment.pk), "present": False}

    def everyone(self):
        return [self.present(self.first, self.worker), self.present(self.second, self.neighbour)]

    def test_days_are_recorded_in_order_and_completed_with_every_household(self):
        self.prepare()
        with self.assertRaisesMessage(ValidationError, "Complete Day 1 first"):
            self.save(2, self.date(2), self.everyone())
        self.save(1, self.date(3), [self.present(self.first, self.worker, "Late")], complete=False)
        self.assertEqual(self.muster.days.get().status, PwpMusterDay.CAPTURED)
        with self.assertRaisesMessage(ValidationError, "1 not recorded yet"):
            self.save(1, self.date(3), [self.present(self.first, self.worker)])
        self.save(1, self.date(3), [self.present(self.first, self.worker, "Late"), self.absent(self.second)])
        self.assertEqual(PwpDailyAttendance.objects.get(present=True).remarks, "Late")
        with self.assertRaisesMessage(ValidationError, "already Day 1"):
            self.save(2, self.date(3), self.everyone())
        self.save(2, self.date(2), self.everyone())
        with self.assertRaisesMessage(ValidationError, "must stay completed"):
            self.save(1, self.date(3), self.everyone(), complete=False)

    def test_moving_a_day_to_another_date_moves_its_attendance(self):
        self.prepare()
        self.save(1, self.date(3), self.everyone())
        self.save(1, self.date(4), self.everyone())
        self.assertEqual(set(self.muster.attendance.values_list("work_date", flat=True)), {self.date(4)})

    def test_submitting_needs_every_working_day_completed(self):
        self.prepare(working_days=2)
        self.save(1, self.date(3), self.everyone())
        with self.assertRaisesMessage(ValidationError, "Complete all 2 working days"):
            execute(self.paa, "submit_muster", {"id": self.muster.pk})
        self.save(2, self.date(2), self.everyone())
        execute(self.paa, "submit_muster", {"id": self.muster.pk})
        self.assertEqual(PwpMuster.objects.get(pk=self.muster.pk).status, "PAA_REVIEW")
        with self.assertRaisesMessage(ValidationError, "locked"):
            self.save(2, self.date(2), self.everyone())

    def test_working_day_limits_count_per_member(self):
        self.prepare()
        PwpMuster.objects.filter(pk=self.muster.pk).update(maximum_monthly_days=1)
        self.muster.refresh_from_db()
        self.save(1, self.date(3), self.everyone())
        with self.assertRaisesMessage(ValidationError, "monthly limit of 1"):
            self.save(2, self.date(2), self.everyone())
        # the same household sends the son instead
        self.save(2, self.date(2), [self.present(self.first, self.son), self.absent(self.second)])

    def test_working_days_are_chosen_within_the_month(self):
        self.register()
        spd = self.listed_spd()
        with self.assertRaisesMessage(ValidationError, "Choose between 1 and"):
            execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month,
                                                "working_days": 40})

    def listed_spd(self):
        result = execute(self.paa, "capture_spd", {"programme_id": self.programme.pk, "client_reference": str(uuid4()),
            "location_id": self.location.pk, "name": "Site", "sector": "Roads", "budget": "1",
            "start_date": self.programme.start_date, "end_date": self.programme.end_date})
        execute(self.paa, "paa_spd", {"id": result["id"], "decision": "APPROVED"})
        execute(self.tmu, "tmu_spd", {"id": result["id"], "decision": "APPROVED"})
        spd = PwpSpd.objects.get(pk=result["id"])
        PwpParticipantList.objects.create(created_by=self.paa, spd=spd, status="APPROVED")
        return spd

    def test_muster_query_shows_listed_members_days_and_limits(self):
        self.prepare()
        self.save(1, self.date(3), [self.present(self.first, self.son), self.absent(self.second)])
        response = graphene.Schema(query=Query, mutation=Mutation).execute(
            'query($id: UUID!) { pwpMuster(musterId: $id) }', variable_values={"id": str(self.muster.pk)},
            context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(response.errors, response.errors)
        data = response.data["pwpMuster"]
        first = next(household for household in data["households"] if household["code"] == self.group.code)
        self.assertEqual({member["first_name"]: member["days_total"] for member in first["members"]},
                         {"PWP": 0, "Son": 1})
        self.assertEqual([day["status"] for day in data["days"]], ["COMPLETED", None, None])
        self.assertEqual(data["days"][0]["present"], 1)
        self.assertEqual(data["suggested_date"], str(self.date(2)))
        self.assertEqual(data["present_days"], 1)
        self.assertEqual(data["amount"], "3000.00")

    def test_lists_of_muster_rolls_and_programme_settings(self):
        self.prepare()
        self.save(1, self.date(3), self.everyone())
        schema = graphene.Schema(query=Query, mutation=Mutation)
        context = SimpleNamespace(user=self.paa)
        period = f"{self.day.year}-{self.day.month:02d}"
        response = schema.execute('query($p: String) { pwpMusters(period: $p, status: "DRAFT") }',
                                  variable_values={"p": period}, context_value=context)
        self.assertIsNone(response.errors, response.errors)
        rows = response.data["pwpMusters"]["musters"]
        self.assertEqual([(row["days_completed"], row["present"], row["amount"]) for row in rows], [(1, 2, "6000.00")])
        response = schema.execute('{ pwpMusters(status: "APPROVED") }', context_value=context)
        self.assertEqual(response.data["pwpMusters"]["total_count"], 0)
        response = schema.execute('{ pwpProgrammeSettings }', context_value=context)
        self.assertIsNone(response.errors, response.errors)
        programme = next(item for item in response.data["pwpProgrammeSettings"]["programmes"] if item["code"] == "PWP-TEST")
        self.assertEqual(programme["wage"]["daily_wage"], "3000.00")
        self.assertEqual(programme["working_days"]["maximum_monthly_days"], "20")

    def test_hub_counts_work_waiting_and_by_stage(self):
        self.prepare()
        self.save(1, self.date(3), self.everyone())
        returned = execute(self.paa, "capture_spd", {"programme_id": self.programme.pk, "client_reference": str(uuid4()),
            "location_id": self.location.pk, "name": "Second", "sector": "Roads", "budget": "1",
            "start_date": self.programme.start_date, "end_date": self.programme.end_date})
        execute(self.paa, "paa_spd", {"id": returned["id"], "decision": "RETURNED", "comment": "Fix"})
        schema = graphene.Schema(query=Query, mutation=Mutation)
        response = schema.execute("{ pwpHub }", context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(response.errors, response.errors)
        hub = response.data["pwpHub"]
        todo = {item["key"]: item["count"] for item in hub["todo"]}
        self.assertEqual(todo["returned_spds"], 1)
        self.assertEqual(todo["recording"], 1)
        self.assertEqual(hub["subprojects"]["attendance"], 1)
        self.assertEqual(hub["muster_rolls"]["recording"], 1)
        self.assertEqual(hub["this_month"]["participants"], 3)
        listed = schema.execute('{ pwpSpds(status: "RETURNED") }', context_value=SimpleNamespace(user=self.paa))
        self.assertEqual(listed.data["pwpSpds"]["total_count"], 1)
        listed = schema.execute('{ pwpSpds(status: "LIST_REVIEW") }', context_value=SimpleNamespace(user=self.paa))
        self.assertEqual(listed.data["pwpSpds"]["total_count"], 0)

    def test_menu_migration_orders_the_hub_first_and_reverses(self):
        import importlib
        migration = importlib.import_module("public_works_programs.migrations.0019_hub_menu_order")
        config = {"menus": [{"id": "PublicWorksMainMenu", "submenus": [dict(entry) for entry in migration.PREVIOUS]},
                            {"id": "Other", "submenus": [{"id": "x", "position": 1}]}]}
        forward = migration.set_menu(migration.ORDER)(config)
        self.assertEqual([entry["name"] for entry in forward["menus"][0]["submenus"]],
                         ["Hub", "Subprojects", "Attendance & payroll", "Wage & working days", "Sectors",
                          "Programme locations"])
        self.assertEqual(forward["menus"][1], config["menus"][1])
        self.assertEqual(migration.set_menu(migration.PREVIOUS)(forward), config)

    def approve_muster(self, muster):
        execute(self.paa, "submit_muster", {"id": muster.pk})
        execute(self.paa, "paa_muster", {"id": muster.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_muster", {"id": muster.pk, "decision": "APPROVED"})

    def test_one_payroll_per_region_and_month_pays_each_household_once(self):
        from unittest.mock import patch
        from payroll.models import BenefitConsumption
        from payroll.services import PayrollService
        from public_works_programs.workflow import region_of
        self.prepare(working_days=1)
        first = self.muster
        self.save(1, self.date(3), [self.present(self.first, self.worker), self.present(self.second, self.neighbour)])
        # a second subproject in the same region and month: the first household sends the son there
        spd = self.listed_spd()
        PwpParticipant.objects.create(created_by=self.paa, participant_list=spd.participant_list,
                                      enrollment=self.first, individual=self.son)
        second = PwpMuster.objects.get(pk=execute(self.paa, "create_muster", {
            "spd_id": spd.pk, "year": self.day.year, "month": self.day.month, "working_days": 1})["id"])
        self.muster = second
        self.save(1, self.date(2), [self.present(self.first, self.son)])
        self.approve_muster(first)
        schema = graphene.Schema(query=Query, mutation=Mutation)
        periods = schema.execute("{ pwpPayrollPeriods }", context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(periods.errors, periods.errors)
        period = periods.data["pwpPayrollPeriods"]["periods"][0]
        self.assertEqual((period["state"], period["approved"], len(period["open"])), ("WAITING", 1, 1))
        data = {"programme_id": self.programme.pk, "region_id": region_of(self.location).pk, "year": self.day.year,
                "month": self.day.month, "payment_plan_id": self.payment_plan.pk, "payment_cycle_id": self.cycle.pk,
                "payment_method": self.payment_method}
        with self.assertRaisesMessage(ValidationError, "still open: Site"):
            execute(self.paa, "generate_region_payroll", data)
        self.approve_muster(second)
        with patch.object(PayrollService, "create_accept_payroll_task"):
            result = execute(self.paa, "generate_region_payroll", data)
        self.assertEqual((result["households"], result["present_days"], result["amount"]), (2, 3, "9000.00"))
        amounts = sorted(BenefitConsumption.objects.filter(type="PWP").values_list("amount", flat=True))
        self.assertEqual(amounts, [3000, 6000])  # the first household is paid once for both of its days
        self.assertEqual(set(PwpMuster.objects.values_list("payroll_id", flat=True)), {UUID(result["payroll_id"])})
        periods = schema.execute("{ pwpPayrollPeriods }", context_value=SimpleNamespace(user=self.paa))
        self.assertEqual(periods.data["pwpPayrollPeriods"]["periods"][0]["state"], "PAID")
