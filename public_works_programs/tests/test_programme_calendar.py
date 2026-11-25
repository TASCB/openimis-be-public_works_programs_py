"""Programme months and dated wage rates: a muster roll takes its month's rate and, once a programme has months,
must be for one of them."""
import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import graphene
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from public_works_programs.schema import Mutation, Query
from public_works_programs.tests import test_pwp_workflow as base
from public_works_programs.workflow import execute, rate_for
from public_works_programs.workflow_models import PwpMuster, PwpProgrammeMonth, PwpWageRate, PwpWageSettings


@override_settings(ROW_SECURITY=False)
class ProgrammeCalendarTest(TestCase):
    setUpTestData = base.PwpWorkflowTest.__dict__["setUpTestData"]
    for _name in ("setUp", "register", "capture", "approved_spd", "listed"):
        locals()[_name] = getattr(base.PwpWorkflowTest, _name)

    def month(self, offset=0):
        first = self.day.replace(day=1)
        for _ in range(abs(offset)):
            first = (first - datetime.timedelta(days=1)).replace(day=1) if offset < 0 else \
                (first + datetime.timedelta(days=32)).replace(day=1)
        return first

    def test_a_new_rate_applies_from_its_month_and_earlier_months_keep_theirs(self):
        programme = self.programme
        self.programme.start_date = self.month(-2)
        self.programme.save()
        execute(self.paa, "update_wage_settings", {"programme_id": programme.pk, "daily_wage": "4000",
                                                   "effective_from": self.month().strftime("%Y-%m")})
        # the earlier flat rate became the opening rate, from the programme's start
        self.assertEqual(list(PwpWageRate.objects.order_by("effective_from").values_list("daily_wage", flat=True)),
                         [Decimal("3000"), Decimal("4000")])
        self.assertEqual(rate_for(programme.pk, self.month(-1).year, self.month(-1).month), Decimal("3000"))
        self.assertEqual(rate_for(programme.pk, self.day.year, self.day.month), Decimal("4000"))
        self.assertEqual(PwpWageSettings.objects.get(programme=programme).daily_wage, Decimal("4000"))
        muster = PwpMuster.objects.get(pk=execute(self.paa, "create_muster", {
            "spd_id": self.approved_spd().pk, "year": self.day.year, "month": self.day.month})["id"])
        self.assertEqual(muster.daily_wage, Decimal("4000"))

    def test_only_a_future_rate_can_be_removed(self):
        execute(self.paa, "update_wage_settings", {"programme_id": self.programme.pk, "daily_wage": "5000",
                                                   "effective_from": self.month(2).strftime("%Y-%m")})
        future = PwpWageRate.objects.get(daily_wage=5000)
        opening = PwpWageRate.objects.get(daily_wage=3000)
        with self.assertRaisesMessage(ValidationError, "stays in the history"):
            execute(self.paa, "delete_wage_rate", {"id": opening.pk})
        execute(self.paa, "delete_wage_rate", {"id": future.pk})
        self.assertFalse(PwpWageRate.objects.filter(pk=future.pk).exists())

    def test_programme_months_are_numbered_and_muster_rolls_must_use_them(self):
        spd = self.approved_spd()
        PwpProgrammeMonth.objects.create(created_by=self.paa, programme=self.programme, number=1,
                                         year=self.month(-3).year, month=self.month(-3).month)
        with self.assertRaisesMessage(ValidationError, "is not one of the programme's active months"):
            execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})
        result = execute(self.paa, "generate_programme_months", {"programme_id": self.programme.pk})
        self.assertGreaterEqual(result["created"], 1)
        current = PwpProgrammeMonth.objects.get(programme=self.programme, year=self.day.year, month=self.day.month)
        self.assertEqual(current.number, 2)  # numbering continues after the existing Month 1
        muster = PwpMuster.objects.get(pk=execute(self.paa, "create_muster", {
            "spd_id": spd.pk, "year": self.day.year, "month": self.day.month})["id"])
        self.assertEqual(muster.programme_month, current)
        with self.assertRaisesMessage(ValidationError, "Deactivate it instead"):
            execute(self.paa, "delete_programme_month", {"id": current.pk})
        with self.assertRaisesMessage(ValidationError, "already has a Month 1"):
            execute(self.paa, "save_programme_month", {"programme_id": self.programme.pk, "number": 1,
                                                       "period": self.month(3).strftime("%Y-%m")})
        execute(self.paa, "save_programme_month", {"programme_id": self.programme.pk, "id": current.pk, "number": 2,
                                                   "period": f"{self.day.year}-{self.day.month:02d}", "is_active": False})
        self.assertFalse(PwpProgrammeMonth.objects.get(pk=current.pk).is_active)

    def test_settings_list_rates_and_months(self):
        execute(self.paa, "update_wage_settings", {"programme_id": self.programme.pk, "daily_wage": "3500"})
        execute(self.paa, "generate_programme_months", {"programme_id": self.programme.pk})
        response = graphene.Schema(query=Query, mutation=Mutation).execute(
            "{ pwpProgrammeSettings }", context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(response.errors, response.errors)
        row = next(item for item in response.data["pwpProgrammeSettings"]["programmes"] if item["code"] == "PWP-TEST")
        self.assertEqual(row["wage"]["daily_wage"], "3500.00")
        self.assertTrue(row["wage_rates"])
        self.assertEqual(row["months"][0]["number"], 1)
