"""SRS FR 3.1.1 and 3.1.2: CS-PW households come from those targeted but not enrolled in PCT, and may be
self-targeted in villages where the programme has fewer than 10 enrolled households."""
import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import graphene
from django.core.exceptions import ValidationError
from django.test import TestCase
from core.models import User
from individual.apps import IndividualConfig
from individual.models import Group, GroupIndividual, Individual
from location.test_helpers import create_test_village
from public_works_programs.schema import Mutation, Query
from public_works_programs.workflow import SELF_TARGETING_BELOW, execute
from public_works_programs.workflow_models import PwpHousehold, PwpProgramme


class TargetingTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        from core.test_helpers import create_test_interactive_user
        from social_protection.models import BenefitPlan
        cls.user = User.objects.filter(username="admin").first() or create_test_interactive_user(
            username="admin", password="PwpTest#2026Secure")
        cls.village = create_test_village({"code": "PWP-TGT-V"})
        cls.plan = BenefitPlan(code="PWPTGT", name="PWP targeting", type="GROUP")
        cls.plan.save(user=cls.user)
        cls.pct = BenefitPlan(code="PCTTGT", name="PCT", type="GROUP")
        cls.pct.save(user=cls.user)
        day = datetime.date.today()
        cls.programme = PwpProgramme.objects.create(
            created_by=cls.user, benefit_plan=cls.plan, code="PWP-TGT", name="Targeting", location=cls.village,
            start_date=day.replace(day=1), end_date=day, pmt_cutoff=Decimal("11"))
        cls.programme.operating_locations.set([cls.village])

    def setUp(self):
        for target, value in ((User, "has_perms"), ):
            patcher = patch.object(target, value, return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(IndividualConfig, "pct_benefit_plan_code", "PCTTGT")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.schema = graphene.Schema(query=Query, mutation=Mutation)

    def household(self, code, score=None, location=None):
        group = Group(code=code, location=location or self.village,
                      json_ext={} if score is None else {"pmt_score_household": score})
        group.save(user=self.user)
        person = Individual(first_name=code, last_name="Worker", dob=datetime.date(1990, 1, 1), json_ext={})
        person.save(user=self.user)
        GroupIndividual(group=group, individual=person, role="HEAD").save(user=self.user)
        group.refresh_from_db()
        group.json_ext = {} if score is None else {"pmt_score_household": score}
        group.save(user=self.user)
        return group

    def in_pct(self, group, status="ACTIVE"):
        from social_protection.models import GroupBeneficiary
        GroupBeneficiary(group=group, benefit_plan=self.pct, status=status, json_ext={}).save(user=self.user)

    def query(self, text, **variables):
        result = self.schema.execute(text, variable_values=variables, context_value=SimpleNamespace(user=self.user))
        self.assertIsNone(result.errors, result.errors)
        return result.data

    def register(self, groups, targeting=None):
        data = {"programme_id": self.programme.pk, "household_ids": [str(group.pk) for group in groups]}
        if targeting:
            data["targeting"] = targeting
        return execute(self.user, "register_households", data)

    def test_households_enrolled_in_pct_are_neither_listed_nor_registered(self):
        targeted = self.household("TGT-OK", 12)
        enrolled = self.household("TGT-PCT", 12)
        suspended = self.household("TGT-PCT-S", 12)
        self.in_pct(enrolled)
        self.in_pct(suspended, "SUSPENDED")
        data = self.query("query($id: UUID!) { pwpRegistrationCandidates(programmeId: $id) }", id=str(self.programme.pk))
        codes = {row["code"] for row in data["pwpRegistrationCandidates"]["households"]}
        self.assertEqual(codes, {"TGT-OK"})
        with self.assertRaisesMessage(ValidationError, "TGT-PCT is enrolled in PCT"):
            self.register([targeted, enrolled])
        self.assertFalse(PwpHousehold.objects.exists())
        self.register([targeted])
        enrollment = PwpHousehold.objects.get()
        self.assertEqual(enrollment.targeting, PwpHousehold.PCT_TARGETED)
        self.assertEqual(enrollment.beneficiary.json_ext["targeting_source"], "PCT_TARGETED")

    def test_self_targeting_skips_the_pmt_rule_in_villages_with_few_households(self):
        below = self.household("TGT-LOW", 5)
        unscored = self.household("TGT-NONE")
        data = self.query("query($id: UUID!) { pwpSelfTargetingVillages(programmeId: $id) }", id=str(self.programme.pk))
        villages = data["pwpSelfTargetingVillages"]["villages"]
        self.assertEqual([(row["id"], row["enrolled"], row["open"]) for row in villages],
                         [(self.village.pk, 0, SELF_TARGETING_BELOW)])
        data = self.query("query($id: UUID!, $v: Int!) { pwpSelfTargetingCandidates(programmeId: $id, villageId: $v) }",
                          id=str(self.programme.pk), v=self.village.pk)
        self.assertEqual({row["code"] for row in data["pwpSelfTargetingCandidates"]["households"]}, {"TGT-LOW", "TGT-NONE"})
        with self.assertRaisesMessage(ValidationError, "strictly above its PMT cutoff"):
            self.register([below])
        self.register([below, unscored], PwpHousehold.SELF_TARGETED)
        enrollments = PwpHousehold.objects.order_by("household__code")
        self.assertEqual([(e.targeting, e.pmt_score) for e in enrollments],
                         [("SELF_TARGETED", Decimal("5")), ("SELF_TARGETED", None)])
        self.assertEqual(enrollments[0].beneficiary.json_ext["targeting_source"], "SELF_TARGETED")

    def test_self_targeting_closes_at_ten_enrolled_households(self):
        first = [self.household(f"TGT-{index:02d}", 12) for index in range(SELF_TARGETING_BELOW - 1)]
        self.register(first)
        extra = [self.household("TGT-X1", 3), self.household("TGT-X2", 3)]
        with self.assertRaisesMessage(ValidationError, "self-target at most 1 more there"):
            self.register(extra, PwpHousehold.SELF_TARGETED)
        self.register(extra[:1], PwpHousehold.SELF_TARGETED)
        data = self.query("query($id: UUID!) { pwpSelfTargetingVillages(programmeId: $id) }", id=str(self.programme.pk))
        self.assertEqual(data["pwpSelfTargetingVillages"]["villages"], [])
        with self.assertRaisesMessage(ValidationError, "Self-targeting is for villages with fewer than 10"):
            self.register(extra[1:], PwpHousehold.SELF_TARGETED)

    def test_self_targeting_still_refuses_pct_households(self):
        enrolled = self.household("TGT-PCT-SELF", 3)
        self.in_pct(enrolled)
        data = self.query("query($id: UUID!, $v: Int!) { pwpSelfTargetingCandidates(programmeId: $id, villageId: $v) }",
                          id=str(self.programme.pk), v=self.village.pk)
        self.assertEqual(data["pwpSelfTargetingCandidates"]["households"], [])
        with self.assertRaisesMessage(ValidationError, "enrolled in PCT"):
            self.register([enrolled], PwpHousehold.SELF_TARGETED)
