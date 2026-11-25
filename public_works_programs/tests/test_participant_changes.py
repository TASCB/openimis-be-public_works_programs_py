"""Exits and replacements on an approved participant list: raised, approved by PAA then TMU, applied by date."""
import datetime
from types import SimpleNamespace
from uuid import uuid4

import graphene
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from public_works_programs.schema import Mutation, Query
from public_works_programs.tests import test_muster_days as days
from public_works_programs.workflow import execute
from public_works_programs.workflow_models import PwpMuster, PwpParticipant, PwpParticipantChange


@override_settings(ROW_SECURITY=False)
class ParticipantChangeTest(TestCase):
    """Borrows the muster-day fixture: the first household lists its head and son, the second its head."""
    setUpTestData = days.MusterDayTest.__dict__["setUpTestData"]
    for _name in ("setUp", "register", "prepare", "person", "date", "save", "present", "absent", "everyone"):
        locals()[_name] = getattr(days.MusterDayTest, _name)

    def change(self, person, effective, **data):
        return execute(self.paa, "raise_participant_change", {"spd_id": self.spd.pk, "participant_id": person.pk,
                                                              "reason": "DROPOUT", "effective_date": effective, **data})

    def approve(self, change):
        execute(self.paa, "paa_participant_change", {"id": change["id"], "decision": "APPROVED"})
        execute(self.tmu, "tmu_participant_change", {"id": change["id"], "decision": "APPROVED"})

    def test_an_exit_takes_effect_only_after_both_approvals_and_keeps_worked_days(self):
        self.prepare(working_days=3)
        self.save(1, self.date(4), self.everyone())
        with self.assertRaisesMessage(ValidationError, "must take effect after that"):
            self.change(self.neighbour, self.date(4))
        change = self.change(self.neighbour, self.date(3), reason="DEATH")
        with self.assertRaisesMessage(ValidationError, "already awaiting review"):
            self.change(self.neighbour, self.date(2))
        # not applied yet: the neighbour still works on Day 2
        self.save(2, self.date(3), self.everyone())
        execute(self.paa, "paa_participant_change", {"id": change["id"], "decision": "APPROVED"})
        with self.assertRaisesMessage(ValidationError, "on or after the effective date"):
            execute(self.tmu, "tmu_participant_change", {"id": change["id"], "decision": "APPROVED"})

    def test_after_an_exit_the_household_has_no_one_to_record(self):
        self.prepare(working_days=2)
        self.save(1, self.date(4), self.everyone())
        self.approve(self.change(self.neighbour, self.date(3)))
        self.assertEqual(PwpParticipant.objects.get(individual=self.neighbour).exited_on, self.date(3))
        with self.assertRaisesMessage(ValidationError, "no participant working"):
            self.save(2, self.date(3), self.everyone())
        # completing the day needs only households with someone working that day
        self.save(2, self.date(3), [self.present(self.first, self.worker)])
        self.assertEqual(self.muster.attendance.filter(enrollment=self.second, present=True).count(), 1)

    def test_a_replacement_comes_from_the_same_household_first_and_works_from_the_effective_date(self):
        self.prepare(working_days=2)
        daughter = self.person("Daughter", self.group, "DAUGHTER")
        outsider = self.person("Outsider", self.second.household, "SON")
        with self.assertRaisesMessage(ValidationError, "from the same household first: Daughter Member"):
            self.change(self.worker, self.date(3), replacement_id=outsider.pk)
        self.save(1, self.date(4), self.everyone())
        self.approve(self.change(self.worker, self.date(3), replacement_id=daughter.pk))
        joined = PwpParticipant.objects.get(individual=daughter)
        self.assertEqual(joined.joined_on, self.date(3))
        with self.assertRaisesMessage(ValidationError, "not a registered participant of this SPD on"):
            self.save(2, self.date(3), [self.present(self.first, self.worker), self.present(self.second, self.neighbour)])
        self.save(2, self.date(3), [self.present(self.first, daughter), self.present(self.second, self.neighbour)])

    def test_changes_are_returned_withdrawn_and_shown_on_the_subproject(self):
        self.prepare(working_days=1)
        change = self.change(self.son, self.date(3), note="Moved to Arusha")
        execute(self.paa, "paa_participant_change", {"id": change["id"], "decision": "RETURNED", "comment": "Wrong date"})
        again = self.change(self.son, self.date(2), reason="MIGRATION")
        with self.assertRaisesMessage(ValidationError, "Only the user who raised"):
            execute(self.tmu, "withdraw_participant_change", {"id": again["id"]})
        response = graphene.Schema(query=Query, mutation=Mutation).execute(
            'query($id: UUID!) { pwpSpd(spdId: $id) }', variable_values={"id": str(self.spd.pk)},
            context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(response.errors, response.errors)
        detail = response.data["pwpSpd"]["participant_list"]
        self.assertEqual([item["status"] for item in detail["changes"]], ["IN_REVIEW", "RETURNED"])
        son = next(member for household in detail["households"] for member in household["members"]
                   if member["first_name"] == "Son")
        self.assertTrue(son["change_pending"])
        execute(self.paa, "withdraw_participant_change", {"id": again["id"]})
        self.assertEqual(PwpParticipantChange.objects.get(pk=again["id"]).status, "WITHDRAWN")

    def test_candidates_can_be_limited_to_households_with_someone_available(self):
        self.prepare(working_days=1)
        schema = graphene.Schema(query=Query, mutation=Mutation)
        query = 'query($id: UUID!) { pwpSpdCandidates(spdId: $id, available: true) }'
        found = schema.execute(query, variable_values={"id": str(self.spd.pk)}, context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(found.errors, found.errors)
        self.assertEqual(found.data["pwpSpdCandidates"]["total_count"], 0)  # everyone who can work is listed
        self.person("Daughter", self.group, "DAUGHTER")
        found = schema.execute(query, variable_values={"id": str(self.spd.pk)}, context_value=SimpleNamespace(user=self.paa))
        self.assertEqual([row["code"] for row in found.data["pwpSpdCandidates"]["households"]], [self.group.code])
