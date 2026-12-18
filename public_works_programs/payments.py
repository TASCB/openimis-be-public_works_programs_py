"""Paying a month's payroll (SRS FR 3.1.14-3.1.19), after `generate_month_payroll` has made it (FR 3.1.13).

1. Each PAA reviews its share of the payroll: the lines of its subprojects (PwpPayrollReview, flow
   PWP_PAYROLL_APPROVAL, FR 3.1.14). A PAA may return its share; TMU then sends it again or withdraws the payroll.
2. TMU prepares the electronic payment lists, one per PAA: each line paired with the payment account the payment
   module (tasaf_payment) would pay it to, by that module's own rule (PwpEpaymentList, FR 3.1.17).
3. Each PAA reviews and approves its list (flow PWP_EPAYMENT_APPROVAL: PAA review, PAA approval; FR 3.1.18).
4. The payroll goes to acceptance (openIMIS's payroll acceptance task). Once accepted it is in its payment cycle's
   window, and the payment module generates, signs off and sends the payments to MUSE and records what MUSE reports,
   as for every programme: nothing of that is repeated here.
5. Every line recorded as paid gets a numbered payment receipt note (PwpPaymentReceipt, FR 3.1.19): ELECTRONIC from
   the payment module's settled transfers, MANUAL for lines paid outside the electronic lists, recorded by TMU.

The payment module is read and its rules reused (eligible accounts, which payroll lines are on a live paylist,
masking), never changed. Without it, every line counts as one without an electronic account.
"""
import datetime
import logging
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import approvals
from .workflow_models import (PwpEpaymentList, PwpMuster, PwpPaymentReceipt, PwpPayrollBatch, PwpPayrollReview,
                              PwpWorkflowEvent)

logger = logging.getLogger(__name__)

PAYROLL = "gql_pwp_payroll_perms"
VIEW = "gql_work_attendance_search_perms"
RECORD = "gql_pwp_payment_record_perms"

ACTIONS = {
    # who signs a review step is the approval flow's business; the reviewer's PAA must lie in their area
    "review_payroll_share": VIEW,
    "resend_payroll_share": PAYROLL,
    "withdraw_month_payroll": PAYROLL,
    "prepare_epayment_lists": PAYROLL,
    "review_epayment_list": VIEW,
    "record_manual_payments": RECORD,
}
CHANNELS = ("Cash", "Cheque", "Bank transfer", "Mobile money")
PAYEE_LABEL = {"BENEFICIARY": "Beneficiary household", "CMC": "Committee member (CMC)", "LSP": "Local service provider"}


def execute(user, action, data):
    if action == "review_payroll_share":
        return _decide(user, PwpPayrollReview, data)
    if action == "review_epayment_list":
        return _decide(user, PwpEpaymentList, data)
    if action == "resend_payroll_share":
        return resend_share(user, data)
    if action == "withdraw_month_payroll":
        return withdraw(user, data)
    if action == "prepare_epayment_lists":
        return prepare_epayment_lists(user, data)
    if action == "record_manual_payments":
        return record_manual_payments(user, data)
    raise ValidationError("Unknown payment action.")


def today():
    return timezone.localdate() if settings.USE_TZ else datetime.date.today()


def now():
    return timezone.now() if settings.USE_TZ else datetime.datetime.now()


def at_noon(day):
    moment = datetime.datetime.combine(day, datetime.time(12, 0))
    return timezone.make_aware(moment) if settings.USE_TZ else moment


# --- where a line is paid from ---------------------------------------------------------------------------------

def paa_of(location):
    """The PAA (district) a place lies in, itself when it is one."""
    from .workflow import lineage
    return next((place for place in lineage(location) if place.type == "D"), None)


def muster_paas(musters):
    """{muster id (str): PAA} for muster rolls; every subproject lies in a PAA."""
    paas = {}
    for muster in musters:
        paa = paa_of(muster.spd.location)
        if paa is None:
            raise ValidationError(f"The subproject {muster.spd.name} lies in no PAA (district), so its pay cannot be "
                                  f"reviewed.")
        paas[str(muster.pk)] = paa
    return paas


def primary_paa(paa_amounts):
    """The PAA a line is paid from: where most of it was earned (the lower id on a tie, so it is stable)."""
    return max(paa_amounts.items(), key=lambda item: (item[1], -item[0]))[0]


def line_paa_fields(paa_amounts):
    """json_ext fields of a payroll line: the PAA it is paid from and what was earned in each PAA."""
    return {"paa_id": primary_paa(paa_amounts),
            "paa_amounts": {str(paa): str(amount) for paa, amount in paa_amounts.items()}}


def start_reviews(user, batch, line_paas):
    """FR 3.1.14: one review per PAA of the payroll, of the lines paid from it: the same lines its electronic list,
    printout and line list show. `line_paas` is [{paa id: amount}] per line."""
    from location.models import Location
    shares = {}
    for amounts in line_paas:
        share = shares.setdefault(primary_paa(amounts), {"payees": 0, "amount": Decimal(0)})
        share["payees"] += 1
        share["amount"] += sum((Decimal(amount) for amount in amounts.values()), Decimal(0))
    for paa in Location.objects.filter(pk__in=list(shares)).order_by("name"):
        review = PwpPayrollReview(created_by=user, batch=batch, paa=paa, payees=shares[paa.pk]["payees"],
                                  amount=shares[paa.pk]["amount"])
        approvals.start_review(user, review)
        review.save()
    batch.status = PwpPayrollBatch.PAA_REVIEW
    batch.save(update_fields=["status", "updated_at"])


# --- reviews ---------------------------------------------------------------------------------------------------

def _decide(user, model, data):
    obj = model.objects.select_for_update().select_related("batch", "paa").get(pk=data["id"])
    from .workflow import within_user_area
    if not within_user_area(user, [obj.paa]):
        raise PermissionDenied(f"{obj.paa.name} lies outside your area, so you cannot review its payment.")
    obj = approvals.decide(user, obj, data.get("decision"), data.get("comment"))
    return {"id": str(obj.pk), "status": obj.status, "batch_status": PwpPayrollBatch.objects.get(pk=obj.batch_id).status}


def after_review(obj):
    """Called by approvals.sync once a review or list is decided, on a Public Works page or in the approvals inbox."""
    batch = PwpPayrollBatch.objects.select_for_update().get(pk=obj.batch_id)
    rows = batch.reviews if isinstance(obj, PwpPayrollReview) else batch.epayment_lists
    statuses = set(rows.values_list("status", flat=True))
    previous = batch.status
    if obj.status == "RETURNED":
        batch.status = PwpPayrollBatch.RETURNED
    elif statuses == {"APPROVED"}:
        if isinstance(obj, PwpPayrollReview):
            batch.status = PwpPayrollBatch.EPAYMENT
        elif previous != PwpPayrollBatch.ACCEPTANCE:  # once: a decision synced twice does not ask twice
            batch.status = PwpPayrollBatch.ACCEPTANCE
            from payroll.services import PayrollService
            # on behalf of TMU, who generated it; accepting it is openIMIS's payroll acceptance task
            PayrollService(batch.created_by).create_accept_payroll_task(batch.payroll_id, {})
    if batch.status != previous:
        batch.save(update_fields=["status", "updated_at"])
        what = "payroll" if isinstance(obj, PwpPayrollReview) else "electronic payment list"
        comment = {PwpPayrollBatch.RETURNED: f"{obj.paa.name} returned its {what}",
                   PwpPayrollBatch.EPAYMENT: "Every PAA approved its share; the electronic payment lists can be prepared",
                   PwpPayrollBatch.ACCEPTANCE: "Every PAA approved its electronic payment list; sent for acceptance"}
        PwpWorkflowEvent.objects.create(created_by=batch.created_by, object_id=batch.pk, action="payroll_stage",
                                        from_status=previous, to_status=batch.status,
                                        comment=comment.get(batch.status, ""))


def _batch(user, pk, lock=True):
    from .workflow import programme_for
    query = PwpPayrollBatch.objects.select_related("programme", "payroll")
    batch = (query.select_for_update(of=("self",)) if lock else query).get(pk=pk)
    programme_for(user, batch.programme_id)
    return batch


def resend_share(user, data):
    """A returned share goes to its PAA again, with what TMU did about it."""
    review = PwpPayrollReview.objects.select_for_update().select_related("batch").get(pk=data["id"])
    batch = _batch(user, review.batch_id)
    if review.status != PwpPayrollReview.RETURNED:
        raise ValidationError("Only a returned payroll share can be sent again.")
    approvals.start_review(user, review)
    review.save()
    if not batch.reviews.filter(status=PwpPayrollReview.RETURNED).exists():
        batch.status = PwpPayrollBatch.PAA_REVIEW
        batch.save(update_fields=["status", "updated_at"])
    PwpWorkflowEvent.objects.create(created_by=user, object_id=review.pk, action="resend_payroll_share",
                                    from_status="RETURNED", to_status=review.status,
                                    comment=str(data.get("comment") or "").strip())
    return {"id": str(review.pk), "status": review.status, "batch_status": batch.status}


WITHDRAWABLE = (PwpPayrollBatch.PAA_REVIEW, PwpPayrollBatch.RETURNED, PwpPayrollBatch.EPAYMENT,
                PwpPayrollBatch.EPAYMENT_REVIEW)


def withdraw(user, data):
    """Take back a payroll that has not gone to acceptance: its lines and payroll are removed and its muster rolls
    released, so the month can be corrected and generated again."""
    from payroll.models import BenefitConsumption, Payroll, PayrollBenefitConsumption
    batch = _batch(user, data["id"])
    if batch.status not in WITHDRAWABLE:
        raise ValidationError("This payroll has gone to acceptance, so it can no longer be withdrawn.")
    reason = str(data.get("reason") or "").strip()
    if not reason:
        raise ValidationError("Explain why the payroll is withdrawn.")
    for row in list(batch.reviews.all()) + list(batch.epayment_lists.all()):
        approvals.cancel_open(user, row)
    links = PayrollBenefitConsumption.objects.filter(payroll_id=batch.payroll_id)
    BenefitConsumption.objects.filter(pk__in=links.values("benefit_id")).update(is_deleted=True)
    links.update(is_deleted=True)
    musters = list(PwpMuster.objects.filter(payroll_id=batch.payroll_id))
    PwpMuster.objects.filter(payroll_id=batch.payroll_id).update(payroll=None)
    payroll_id, label = batch.payroll_id, f"{batch.payroll.name}: withdrawn. {reason}"
    batch.delete()
    Payroll.objects.filter(pk=payroll_id).update(is_deleted=True)
    from .workflow import event
    event(user, batch.programme, "withdraw_payroll", comment=label)
    for muster in musters:
        event(user, muster, "withdraw_payroll", muster.status, label)
    return {"id": str(data["id"]), "withdrawn": True, "musters_released": len(musters)}


# --- lines -----------------------------------------------------------------------------------------------------

def batch_benefits(batch):
    from payroll.models import BenefitConsumption, PayrollBenefitConsumption
    return BenefitConsumption.objects.filter(
        pk__in=PayrollBenefitConsumption.objects.filter(payroll_id=batch.payroll_id, is_deleted=False).values("benefit_id"),
        is_deleted=False)


def line_paa(benefit):
    return (benefit.json_ext or {}).get("paa_id")


def _name(person):
    return " ".join(filter(None, [person.first_name, person.last_name])) if person else ""


def _payment_module():
    """The payment module's rules, or None where it is not installed."""
    try:
        from tasaf_payment import services
        from tasaf_payment.masking import mask
        from tasaf_payment.models import PaylistItem, PaylistItemStatus
    except ImportError:
        return None
    return {"eligible": services.eligible_accounts, "of": services.accounts_of, "live": services.benefits_on_a_paylist,
            "mask": mask, "items": PaylistItem, "status": PaylistItemStatus}


def account_for(module, individual_id):
    """The account the payment module would pay this person to (its own rule, BANK before MOBILE), or None."""
    if module is None:
        return None
    return module["of"](module["eligible"](), individual_id).order_by("fsp_type", "account_number").first()


def prepare_epayment_lists(user, data):
    """FR 3.1.17: each PAA's electronic payment list, its lines paired with their accounts. Prepared once every PAA has
    approved its share; a returned list is prepared again (accounts may have been verified meanwhile)."""
    batch = _batch(user, data["id"])
    returned = batch.epayment_lists.filter(status=PwpEpaymentList.RETURNED)
    if batch.status == PwpPayrollBatch.EPAYMENT:
        paas = list(batch.reviews.values_list("paa_id", flat=True))
    elif batch.status == PwpPayrollBatch.RETURNED and returned.exists() \
            and not batch.reviews.exclude(status=PwpPayrollReview.APPROVED).exists():
        paas = list(returned.values_list("paa_id", flat=True))
    else:
        raise ValidationError("The electronic payment lists are prepared once every PAA has approved its payroll share.")
    module = _payment_module()
    by_paa = {}
    for benefit in batch_benefits(batch).select_related("individual").order_by("code"):
        if line_paa(benefit) in paas:
            by_paa.setdefault(line_paa(benefit), []).append(benefit)
    from location.models import Location
    made = []
    for paa in Location.objects.filter(pk__in=paas).order_by("name"):
        lines, totals = [], {"with": [0, Decimal(0)], "without": [0, Decimal(0)]}
        for benefit in by_paa.get(paa.pk, []):
            account = account_for(module, benefit.individual_id)
            ext = benefit.json_ext or {}
            lines.append({"benefit_id": str(benefit.pk), "payee": _name(benefit.individual),
                          "payee_type": ext.get("payee_type", "BENEFICIARY"), "amount": str(benefit.amount),
                          "days": ext.get("days_worked"), "account_id": str(account.pk) if account else None,
                          "account": module["mask"](account.account_number) if account else "",
                          "fsp_type": account.fsp_type if account else "", "fsp_name": account.fsp_name if account else ""})
            key = "with" if account else "without"
            totals[key][0] += 1
            totals[key][1] += benefit.amount
        epayment = PwpEpaymentList.objects.filter(batch=batch, paa=paa).first() or PwpEpaymentList(
            created_by=user, batch=batch, paa=paa)
        epayment.lines = lines
        epayment.with_account, epayment.with_account_amount = totals["with"]
        epayment.without_account, epayment.without_account_amount = totals["without"]
        approvals.start_review(user, epayment)
        epayment.save()
        made.append({"paa": paa.name, "with_account": totals["with"][0], "without_account": totals["without"][0]})
    batch.status = PwpPayrollBatch.EPAYMENT_REVIEW
    batch.save(update_fields=["status", "updated_at"])
    from .workflow import event
    event(user, batch, "prepare_epayment_lists", comment="; ".join(
        f"{row['paa']}: {row['with_account']} with an account, {row['without_account']} without" for row in made))
    return {"id": str(batch.pk), "status": batch.status, "lists": made}


# --- payment and receipts --------------------------------------------------------------------------------------

def payment_stage(batch):
    """Where the payroll is: its review stage, then acceptance, payment, paid."""
    if batch.status != PwpPayrollBatch.ACCEPTANCE:
        return batch.status
    status = str(batch.payroll.status)
    if status == "REJECTED":
        return "REJECTED"
    if status == "PENDING_APPROVAL":
        return "ACCEPTANCE"
    from .reconciliation import accounts
    if status == "RECONCILED" or all(row["outstanding"] <= 0 for row in accounts(batch).values()):
        mark_paid(batch)
        return "PAID"
    return "PAYMENT"


def mark_paid(batch):
    """Record when the payroll was first fully paid: its subprojects' progress updates are then due (FR 3.1.23)."""
    if batch.paid_at is None:
        PwpPayrollBatch.objects.filter(pk=batch.pk, paid_at__isnull=True).update(paid_at=now())
        batch.paid_at = now()


def _next_number(year):
    prefix = f"PWP-RN-{year}-"
    last = PwpPaymentReceipt.objects.filter(number__startswith=prefix).order_by("-number").values_list(
        "number", flat=True).first()
    return f"{prefix}{(int(last[len(prefix):]) if last else 0) + 1:06d}"


def _issue(user, batch, benefit, **fields):
    """Create the receipt with the next number; two receipts numbered at once retry with the next one."""
    ext = benefit.json_ext or {}
    household = ""
    if ext.get("pwp_household_id"):
        from .workflow_models import PwpHousehold
        household = PwpHousehold.objects.filter(pk=ext["pwp_household_id"]).values_list(
            "household__code", flat=True).first() or ""
    from location.models import Location
    paa = Location.objects.filter(pk=ext.get("paa_id")).first() if ext.get("paa_id") else None
    details = {"household": household, "days": ext.get("days_worked"), "period": ext.get("period"),
               "programme": batch.programme.code, "programme_name": batch.programme.name,
               "region": ext.get("region", ""), "paa": paa.name if paa else "", "line": benefit.code,
               "payee_label": PAYEE_LABEL.get(ext.get("payee_type", "BENEFICIARY"), ext.get("payee_type"))}
    for attempt in range(5):
        try:
            with transaction.atomic():
                return PwpPaymentReceipt.objects.create(
                    created_by=user, number=_next_number(fields["paid_at"].year), batch=batch, benefit=benefit, paa=paa,
                    payee=_name(benefit.individual), payee_type=ext.get("payee_type", "BENEFICIARY"),
                    details=details, **fields)
        except IntegrityError:
            # the same transfer receipted meanwhile (another reader of the payroll): keep that one
            if fields.get("paylist_item") and PwpPaymentReceipt.objects.filter(paylist_item=fields["paylist_item"]).exists():
                return PwpPaymentReceipt.objects.get(paylist_item=fields["paylist_item"])
            if attempt == 4:
                raise
    return None


def sync_receipts(batch, user=None):
    """FR 3.1.19: a receipt for each line the payment module records as paid (its settled transfers). Idempotent."""
    module = _payment_module()
    if module is None:
        return 0
    benefits = batch_benefits(batch)
    items = module["items"].objects.filter(
        benefit_consumption__in=benefits, status=module["status"].PROCESSED, is_deleted=False,
        paylist__is_deleted=False).exclude(
        pk__in=PwpPaymentReceipt.objects.filter(paylist_item__isnull=False).values("paylist_item")).select_related(
        "payment_account", "benefit_consumption__individual")
    made = 0
    for item in items:
        paid_at = item.settled_at or item.date_updated or now()
        _issue(user or batch.created_by, batch, item.benefit_consumption, method=PwpPaymentReceipt.ELECTRONIC,
               amount=item.net_amount if item.net_amount is not None else item.amount, paid_at=paid_at,
               reference=item.muse_reference or item.end_to_end_id or "",
               account=module["mask"](item.payment_account.account_number) if item.payment_account_id else "",
               channel=item.payment_account.fsp_name if item.payment_account_id else "", paylist_item=item.pk,
               covers=item.benefit_consumption.amount)  # the provider's charge is not a shortfall
        made += 1
    return made


def record_manual_payments(user, data):
    """Lines paid outside the electronic lists (no eligible account, a committee member or service provider, or a
    transfer the payment module reports unapplied), or the balance of an underpaid line: TMU records how and when each
    was paid, and gets its receipt. Each line is paid what is outstanding on it (FR 3.1.20); approved unpaid and
    underpaid cases on it are resolved."""
    from payroll.models import BenefitConsumptionStatus
    from . import reconciliation
    batch = _batch(user, data["id"])
    if payment_stage(batch) not in ("PAYMENT", "PAID"):
        raise ValidationError("Payments are recorded once the payroll is accepted for payment.")
    channel = str(data.get("channel") or "").strip()
    if channel not in CHANNELS:
        raise ValidationError(f"Choose how it was paid: {', '.join(CHANNELS)}.")
    reference = str(data.get("reference") or "").strip()
    if not reference:
        raise ValidationError("Enter the payment reference (voucher, cheque or transaction number).")
    try:
        paid_on = datetime.date.fromisoformat(str(data.get("paid_on")))
    except ValueError:
        raise ValidationError("Enter the date it was paid.")
    if paid_on > today():
        raise ValidationError("A payment cannot be recorded in the future.")
    ids = [str(pk) for pk in data.get("benefit_ids") or []]
    if not ids:
        raise ValidationError("Choose the lines that were paid.")
    benefits = list(batch_benefits(batch).filter(pk__in=ids).select_for_update(of=("self",)).select_related("individual"))
    if len(benefits) != len(set(ids)):
        raise ValidationError("Some lines are not in this payroll.")
    lines = reconciliation.accounts(batch, batch_benefits(batch).filter(pk__in=ids))
    for benefit in benefits:
        account = lines[benefit.pk]
        if account["outstanding"] <= 0:
            raise ValidationError(f"{_name(benefit.individual)} is already paid.")
        if account["pending_electronic"]:
            raise ValidationError(f"{_name(benefit.individual)} is on an electronic payment list; the payment module "
                                  f"records that payment.")
        if account["state"] == "UNDER_REVIEW":
            raise ValidationError(f"{_name(benefit.individual)} has an unpaid or underpaid case under review; it is "
                                  f"decided first.")
    paid_at = at_noon(paid_on)
    from payroll.models import BenefitConsumption
    receipts = []
    for benefit in benefits:
        outstanding = lines[benefit.pk]["outstanding"]
        BenefitConsumption.objects.filter(pk=benefit.pk).update(status=BenefitConsumptionStatus.RECONCILED)
        receipts.append(_issue(user, batch, benefit, method=PwpPaymentReceipt.MANUAL, amount=outstanding,
                               covers=outstanding, paid_at=paid_at, reference=reference, channel=channel))
    reconciliation.resolve(user, [benefit.pk for benefit in benefits])
    payment_stage(PwpPayrollBatch.objects.select_related("payroll").get(pk=batch.pk))  # fully paid: noted
    from .workflow import event
    event(user, batch, "record_manual_payments",
          comment=f"{len(receipts)} paid by {channel.lower()} on {paid_on}, reference {reference}")
    return {"id": str(batch.pk), "receipts": [receipt.number for receipt in receipts]}


def receipt_row(receipt):
    return {"id": str(receipt.pk), "number": receipt.number, "method": receipt.method, "payee": receipt.payee,
            "payee_type": receipt.payee_type, "amount": str(receipt.amount), "paid_at": receipt.paid_at.isoformat(),
            "reference": receipt.reference, "account": receipt.account, "channel": receipt.channel,
            "paa": receipt.paa.name if receipt.paa_id else "", "details": receipt.details,
            "recorded_by": receipt.created_by.username if receipt.created_by_id else ""}


def electronic_status(batch):
    """{benefit id: (item status, paylist status)} of the lines on the payment module's live lists."""
    module = _payment_module()
    if module is None:
        return {}
    rows = module["items"].objects.filter(benefit_consumption__in=batch_benefits(batch), is_deleted=False,
                                          paylist__is_deleted=False).order_by("date_created").values_list(
        "benefit_consumption_id", "status", "paylist__status")
    return {str(benefit): (status, paylist) for benefit, status, paylist in rows}

