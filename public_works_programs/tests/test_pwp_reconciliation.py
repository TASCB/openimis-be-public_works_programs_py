"""Payment reconciliation (SRS FR 3.1.20, 3.1.21): unpaid and underpaid cases, reviewed by PAA then TMU, resolved
when the balance is paid, and the subproject payment reconciliation report."""
import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import graphene
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings

from public_works_programs import reports
from public_works_programs.payments import now, today
from public_works_programs.reconciliation import accounts
from public_works_programs.schema import Mutation, Query
from public_works_programs.tests import test_pwp_payments as pay
from public_works_programs.workflow import execute
from public_works_programs.workflow_models import PwpPaymentCase, PwpPaymentReceipt, PwpPayrollBatch


@override_settings(ROW_SECURITY=False)
class PwpReconciliationTest(TestCase):
    setUpTestData = pay.PwpPaymentsTest.__dict__["setUpTestData"]
    setUp = pay.PwpPaymentsTest.setUp
    grant = pay.PwpPaymentsTest.grant
    query = pay.PwpPaymentsTest.query
    generated = pay.PwpPaymentsTest.generated
    to_acceptance = pay.PwpPaymentsTest.to_acceptance
    register = pay.PwpPaymentsTest.register
    capture = pay.PwpPaymentsTest.capture
    approved_spd = pay.PwpPaymentsTest.approved_spd
    listed = pay.PwpPaymentsTest.listed
    muster = pay.PwpPaymentsTest.muster
    attendance = pay.PwpPaymentsTest.attendance

    def accepted(self):
        batch = self.to_acceptance(self.generated())
        batch.payroll.status = "APPROVE_FOR_PAYMENT"
        batch.payroll.save(user=self.tmu)
        from payroll.models import BenefitConsumption
        return PwpPayrollBatch.objects.get(pk=batch.pk), BenefitConsumption.objects.get(type="PWP")

    def record(self, batch, line, **data):
        return execute(self.tmu, "record_payment_case", {"id": batch.pk, "benefit_id": str(line.pk), **data})

    def approve(self, case_id):
        """PAA review by the PAA officer, TMU review by someone else; never by TMU, who recorded it."""
        execute(self.paa, "review_payment_case", {"case_id": case_id, "decision": "APPROVED"})
        execute(self.approver, "review_payment_case", {"case_id": case_id, "decision": "APPROVED"})
        return PwpPaymentCase.objects.get(pk=case_id)

    def account(self, batch, line):
        return accounts(batch)[line.pk]

    def pay_by_hand(self, batch, line, reference="V-9"):
        return execute(self.tmu, "record_manual_payments", {"id": batch.pk, "benefit_ids": [str(line.pk)],
                                                             "channel": "Cash", "reference": reference,
                                                             "paid_on": str(today())})

    def settled(self, batch, line, status="PROCESSED"):
        from tasaf_payment.models import Paylist, PaylistItem, PaymentAccount
        account = PaymentAccount(account_number="0712345678", fsp_type="MOBILE", fsp_name="M-Pesa", is_primary=True)
        account.save(user=self.tmu)
        paylist = Paylist(payroll=batch.payroll, payment_cycle=self.cycle, status="CLOSED", batch_type="MNO")
        paylist.save(user=self.tmu)
        PaylistItem(paylist=paylist, payment_account=account, benefit_consumption=line, amount=3000, net_amount=2900,
                    status=status, muse_reference="MUSE-1", settled_at=now() if status == "PROCESSED" else None
                    ).save(user=self.tmu)

    def test_an_unpaid_line_is_reviewed_and_resolved_when_paid(self):
        batch, line = self.accepted()
        case = self.record(batch, line, kind="UNPAID", reason="ABSENT", note="Away at the market")
        self.assertEqual(self.account(batch, line)["state"], "UNDER_REVIEW")
        # under review: not paid by hand until decided; the maker does not sign it
        with self.assertRaisesMessage(ValidationError, "under review"):
            self.pay_by_hand(batch, line)
        with self.assertRaisesMessage(ValidationError, "sent"):
            execute(self.tmu, "review_payment_case", {"case_id": case["id"], "decision": "APPROVED"})
        self.approve(case["id"])
        account = self.account(batch, line)
        self.assertEqual((account["state"], account["outstanding"], account["paid"]), ("UNPAID", 3000, 0))
        with self.assertRaisesMessage(ValidationError, "already has"):
            self.record(batch, line, kind="UNPAID", reason="ABSENT")
        self.pay_by_hand(batch, line)
        self.assertEqual(PwpPaymentCase.objects.get(pk=case["id"]).status, "RESOLVED")
        self.assertEqual(self.account(batch, line)["state"], "PAID")

    def test_a_part_payment_by_hand_gets_its_receipt_once_approved_and_the_balance_its_own(self):
        batch, line = self.accepted()
        data = dict(kind="UNDERPAID", reason="INSUFFICIENT_FUNDS", amount_paid="2000", channel="Cash", reference="V-1",
                    paid_on=str(today()))
        with self.assertRaisesMessage(ValidationError, "less than the TZS 3000"):
            self.record(batch, line, **{**data, "amount_paid": "3000"})
        case = self.record(batch, line, **data)
        self.assertFalse(PwpPaymentReceipt.objects.exists())
        case = self.approve(case["id"])
        receipt = PwpPaymentReceipt.objects.get()
        self.assertEqual((case.receipt_id, receipt.amount, receipt.covers, receipt.reference), (receipt.pk, 2000, 2000, "V-1"))
        account = self.account(batch, line)
        self.assertEqual((account["state"], account["paid"], account["outstanding"]), ("UNDERPAID", 2000, 1000))
        result = self.pay_by_hand(batch, line, "V-2")
        self.assertEqual(PwpPaymentReceipt.objects.get(number=result["receipts"][0]).amount, 1000)
        self.assertEqual(PwpPaymentCase.objects.get(pk=case.pk).status, "RESOLVED")
        account = self.account(batch, line)
        self.assertEqual((account["state"], account["paid"], account["paid_manual"]), ("PAID", 3000, 3000))

    def test_a_transfer_the_payee_got_less_of_is_underpaid_and_its_balance_paid_by_hand(self):
        batch, line = self.accepted()
        self.settled(batch, line)
        self.assertEqual(self.account(batch, line)["state"], "PAID")
        with self.assertRaisesMessage(ValidationError, "record it as underpaid"):
            self.record(batch, line, kind="UNPAID", reason="ABSENT")
        case = self.approve(self.record(batch, line, kind="UNDERPAID", reason="PROVIDER_SHORT", amount_paid="2500")["id"])
        self.assertEqual((case.paid_before, case.shortfall), (True, 500))
        account = self.account(batch, line)
        self.assertEqual((account["state"], account["paid"], account["outstanding"], account["paid_electronic"]),
                         ("UNDERPAID", 2500, 500, 2500))
        self.pay_by_hand(batch, line)
        account = self.account(batch, line)
        self.assertEqual((account["state"], account["paid"], account["paid_manual"]), ("PAID", 3000, 500))

    def test_a_line_awaiting_the_payment_module_cannot_be_recorded(self):
        batch, line = self.accepted()
        self.settled(batch, line, status="PENDING")
        self.assertEqual(self.account(batch, line)["state"], "ELECTRONIC")
        with self.assertRaisesMessage(ValidationError, "not reported on yet"):
            self.record(batch, line, kind="UNPAID", reason="ABSENT")
        with self.assertRaisesMessage(ValidationError, "electronic payment list"):
            self.pay_by_hand(batch, line)

    def test_a_returned_case_is_corrected_and_sent_again_and_only_its_maker_cancels_it(self):
        batch, line = self.accepted()
        with self.assertRaisesMessage(ValidationError, "Explain the reason"):
            self.record(batch, line, kind="UNPAID", reason="OTHER")
        case = self.record(batch, line, kind="UNDERPAID", reason="WRONG_AMOUNT", amount_paid="1000", channel="Cash",
                           reference="V-1", paid_on=str(today()))
        execute(self.paa, "review_payment_case", {"case_id": case["id"], "decision": "RETURNED",
                                                  "comment": "The voucher says 1500"})
        self.assertEqual(PwpPaymentCase.objects.get(pk=case["id"]).status, "RETURNED")
        with self.assertRaises(PermissionDenied):
            execute(self.paa, "resubmit_payment_case", {"case_id": case["id"], "amount_paid": "1500"})
        execute(self.tmu, "resubmit_payment_case", {"case_id": case["id"], "amount_paid": "1500"})
        case_row = PwpPaymentCase.objects.get(pk=case["id"])
        self.assertEqual((case_row.status, case_row.amount_paid, case_row.shortfall), ("IN_REVIEW", 1500, 1500))
        with self.assertRaises(PermissionDenied):
            execute(self.paa, "cancel_payment_case", {"case_id": case["id"], "reason": "Wrong line"})
        with self.assertRaisesMessage(ValidationError, "Explain why"):
            execute(self.tmu, "cancel_payment_case", {"case_id": case["id"]})
        execute(self.tmu, "cancel_payment_case", {"case_id": case["id"], "reason": "Wrong line"})
        self.assertEqual(self.account(batch, line)["state"], "OUTSTANDING")
        # cancelled: the line can be recorded afresh
        self.record(batch, line, kind="UNPAID", reason="ABSENT")

    def test_cases_need_an_accepted_payroll_and_their_own_right(self):
        batch = self.generated()
        from payroll.models import BenefitConsumption
        line = BenefitConsumption.objects.get(type="PWP")
        with self.assertRaisesMessage(ValidationError, "accepted for payment"):
            self.record(batch, line, kind="UNPAID", reason="ABSENT")
        batch = self.to_acceptance(batch)
        batch.payroll.status = "APPROVE_FOR_PAYMENT"
        batch.payroll.save(user=self.tmu)
        self.grant({self.tmu: ["215001", "215012", "215048"]})
        with self.assertRaises(PermissionDenied):
            self.record(batch, line, kind="UNPAID", reason="ABSENT")

    def test_subproject_reconciliation_report(self):
        batch, line = self.accepted()
        case = self.record(batch, line, kind="UNDERPAID", reason="INSUFFICIENT_FUNDS", amount_paid="2000",
                           channel="Cash", reference="V-1", paid_on=str(today()))
        self.approve(case["id"])
        filters = {"year": self.day.year, "month": self.day.month}
        report = reports.run(self.tmu, "SUBPROJECT_RECONCILIATION", filters)
        row = report["rows"][0]
        self.assertEqual((row["subproject"], row["payees"], Decimal(row["due"]), Decimal(row["paid_manual"]),
                          row["underpaid"], Decimal(row["underpaid_amount"]), Decimal(row["outstanding"])),
                         ("Road repair", 1, 3000, 2000, 1, 1000, 1000))
        self.assertEqual(report["summary"]["rows"][0]["cases"], 1)
        # its own right: not listed, and not run, without it
        self.grant({self.paa: ["215001"]})
        self.assertNotIn("SUBPROJECT_RECONCILIATION", [item["code"] for item in reports.catalogue(self.paa)])
        with self.assertRaises(PermissionDenied):
            reports.run(self.paa, "SUBPROJECT_RECONCILIATION", filters)

    def test_a_line_earned_on_two_subprojects_is_shared_between_them(self):
        if self.day.day == 1:
            self.skipTest("needs two days of the same month")
        first = self.muster()
        self.attendance(first)
        second = self.muster()
        self.attendance(second, work_date=self.day - datetime.timedelta(days=1))
        for muster in (first, second):
            execute(self.paa, "submit_muster", {"id": muster.pk})
            execute(self.paa, "paa_muster", {"id": muster.pk, "decision": "APPROVED"})
            execute(self.tmu, "tmu_muster", {"id": muster.pk, "decision": "APPROVED"})
        result = execute(self.tmu, "generate_month_payroll", {
            "programme_id": self.programme.pk, "year": self.day.year, "month": self.day.month,
            "payment_plan_id": self.payment_plan.pk, "payment_cycle_id": self.cycle.pk,
            "payment_method": self.payment_method})
        batch = self.to_acceptance(PwpPayrollBatch.objects.get(payroll_id=result["payroll_id"]))
        batch.payroll.status = "APPROVE_FOR_PAYMENT"
        batch.payroll.save(user=self.tmu)
        report = reports.run(self.tmu, "SUBPROJECT_RECONCILIATION", {"year": self.day.year, "month": self.day.month})
        self.assertEqual(sorted(Decimal(row["due"]) for row in report["rows"]), [3000, 3000])
        self.assertEqual(Decimal(report["totals"]["due"]), 6000)

    def test_the_payroll_page_shows_cases_and_reconciliation(self):
        batch, line = self.accepted()
        self.record(batch, line, kind="UNPAID", reason="NOT_FOUND")
        payroll = self.query('query($id: UUID!) { pwpPayroll(batchId: $id) }', id=str(batch.pk))["pwpPayroll"]
        self.assertEqual((payroll["cases"][0]["kind"], payroll["cases"][0]["reason_label"], payroll["cases"][0]["mine"]),
                         ("UNPAID", "Payee not found", True))
        self.assertEqual(payroll["progress"]["states"]["UNDER_REVIEW"]["lines"], 1)
        lines = self.query('query($id: UUID!) { pwpPayrollLines(batchId: $id, state: "UNDER_REVIEW") }',
                           id=str(batch.pk))["pwpPayrollLines"]
        self.assertEqual((lines["total_count"], lines["lines"][0]["case"]["kind"]), (1, "UNPAID"))

    def test_the_reconciliation_page_lists_cases_across_payrolls(self):
        batch, line = self.accepted()
        case = self.record(batch, line, kind="UNPAID", reason="NOT_FOUND")
        listed = self.query('{ pwpPaymentCases }')["pwpPaymentCases"]
        self.assertEqual((listed["total_count"], listed["counts"]), (1, {"IN_REVIEW": 1}))
        row = listed["cases"][0]
        self.assertEqual((row["id"], row["payroll"]["id"], row["payroll"]["month"]), (case["id"], str(batch.pk), batch.month))
        self.assertEqual(self.query('{ pwpPaymentCases(status: "APPROVED") }')["pwpPaymentCases"]["total_count"], 0)
        self.assertEqual(self.query('{ pwpPaymentCases(kind: "UNDERPAID") }')["pwpPaymentCases"]["total_count"], 0)
        self.approve(case["id"])
        approved = self.query('{ pwpPaymentCases(status: "APPROVED") }')["pwpPaymentCases"]
        self.assertEqual((approved["total_count"], approved["counts"]), (1, {"APPROVED": 1}))

    def test_the_reconciliation_page_needs_a_reconciliation_right(self):
        from unittest.mock import patch
        from core.models import User
        with patch.object(User, "has_perms", return_value=False):
            with self.assertRaisesMessage(AssertionError, "permission"):
                self.query('{ pwpPaymentCases }')

    # --- progress after payment (SRS FR 3.1.22, 3.1.23) ----------------------------------------------------------

    def test_a_paid_payroll_asks_for_a_progress_update_with_what_was_actually_paid(self):
        from public_works_programs import progress
        from public_works_programs.workflow_models import PwpMuster, PwpProgressUpdate, PwpSpd
        batch, line = self.accepted()
        spd = PwpMuster.objects.get().spd
        self.assertEqual(progress.updates_due(PwpSpd.objects.all()), {})
        case = self.record(batch, line, kind="UNDERPAID", reason="INSUFFICIENT_FUNDS", amount_paid="2000",
                           channel="Cash", reference="V-1", paid_on=str(today()))
        self.approve(case["id"])
        totals = progress.to_date(spd)
        self.assertEqual((totals["amount_due"], totals["amount_paid"]), (3000, 2000))
        self.assertIsNone(PwpPayrollBatch.objects.get(pk=batch.pk).paid_at)
        self.pay_by_hand(batch, line)
        self.assertIsNotNone(PwpPayrollBatch.objects.get(pk=batch.pk).paid_at)
        due = progress.updates_due(PwpSpd.objects.all())
        self.assertEqual([b.pk for b in due[spd.pk]], [batch.pk])
        hub = self.query("{ pwpHub }")["pwpHub"]
        self.assertIn("updates_due", [item["key"] for item in hub["todo"]])
        listed = self.query('{ pwpSpds(status: "UPDATE_DUE") }')["pwpSpds"]
        self.assertEqual([row["id"] for row in listed["spds"]], [str(spd.pk)])
        month = {"spd_id": str(spd.pk), "year": batch.year, "month": batch.month}
        execute(self.paa, "save_progress", dict(month, progress_percent="30"))
        execute(self.paa, "submit_progress", month)
        update = PwpProgressUpdate.objects.get(spd=spd)
        self.assertEqual((update.payroll_batch_id, update.amount_due_to_date, update.amount_paid_to_date),
                         (batch.pk, 3000, 3000))
        self.assertEqual(progress.updates_due(PwpSpd.objects.all()), {})

    def test_overdue_progress_photos_are_listed_until_taken(self):
        import shutil
        import tempfile
        from public_works_programs import progress
        from public_works_programs.tests.test_progress import PNG
        from public_works_programs.workflow_models import PwpSpd
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        muster = self.muster()
        self.attendance(muster)
        PwpSpd.objects.filter(pk=muster.spd_id).update(end_date=self.day + datetime.timedelta(days=90))
        later = self.day + datetime.timedelta(days=25)
        with patch.object(progress, "_today", return_value=later), override_settings(MEDIA_ROOT=media):
            self.assertEqual(progress.photos_overdue(PwpSpd.objects.all()), [muster.spd_id])
            listed = self.query('{ pwpSpds(status: "PHOTO_OVERDUE") }')["pwpSpds"]
            self.assertEqual([row["id"] for row in listed["spds"]], [str(muster.spd_id)])
            for day in (10, 20):
                execute(self.paa, "upload_photo", {"spd_id": str(muster.spd_id), "kind": "PROGRESS", "content": PNG,
                                                   "taken_on": str(self.day), "checkpoint_day": day})
            self.assertEqual(progress.photos_overdue(PwpSpd.objects.all()), [])
