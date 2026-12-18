"""Queries of a month's payroll on its way to payment (SRS FR 3.1.14-3.1.19): see payments.py."""
from decimal import Decimal

import graphene
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, Sum
from graphene.types.generic import GenericScalar

from . import approvals, payments
from .apps import PublicWorksProgramsConfig as Config
from .workflow import programme_for, within_user_area
from .workflow_models import PwpEpaymentList, PwpPaymentReceipt, PwpPayrollBatch, PwpPayrollReview, PwpWorkflowEvent
from .workflow_schema import _page, _user_name


def _open(user, batch_id):
    if not user or not user.is_authenticated or not (
            user.has_perms(Config.gql_work_attendance_search_perms) or user.has_perms(Config.gql_pwp_payroll_perms)):
        raise PermissionDenied("You do not have permission for this PWP operation.")
    batch = PwpPayrollBatch.objects.select_related("programme", "payroll", "created_by").filter(pk=batch_id).first()
    if batch is None:
        raise ValidationError("This payroll no longer exists: it may have been withdrawn.")
    programme_for(user, batch.programme_id)
    return batch


LEGACY = None  # a payroll generated before the PAA reviews: its lines name no PAA


def _paas(user, batch):
    """The PAAs of the payroll this user sees: all for TMU (who pays it), else those in their area. LEGACY for a
    payroll generated before the PAA reviews existed, which TMU sees whole and no one else sees."""
    rows = list(batch.reviews.select_related("paa__parent__parent__parent"))
    payroll_right = user.has_perms(Config.gql_pwp_payroll_perms)
    if not rows:
        return LEGACY if payroll_right else set()
    if payroll_right:
        return {row.paa_id for row in rows}
    return {row.paa_id for row in rows if within_user_area(user, [row.paa])}


def _paa(paa):
    return {"id": paa.pk, "name": paa.name, "region": paa.parent.name if paa.parent_id else ""}


def _lines_in(batch, paas):
    benefits = payments.batch_benefits(batch)
    if paas is LEGACY:
        return benefits
    query = Q()
    for paa_id in paas:
        query |= Q(json_ext__paa_id=paa_id)
    return benefits.filter(query) if paas else benefits.none()


def _progress(batch, benefits):
    """How far payment has got, from the payroll lines and the payment module's lists."""
    from payroll.models import BenefitConsumptionStatus
    status = payments.electronic_status(batch)
    receipts = dict(PwpPaymentReceipt.objects.filter(benefit__in=benefits).values_list("benefit_id", "method"))
    out = {key: {"lines": 0, "amount": Decimal(0)} for key in
           ("all", "paid_electronic", "paid_manual", "on_lists", "unapplied", "not_on_a_list")}
    for pk, amount, line_status in benefits.values_list("pk", "amount", "status"):
        keys = ["all"]
        method = receipts.get(pk)
        item = status.get(str(pk))
        if line_status == BenefitConsumptionStatus.RECONCILED:
            keys.append("paid_manual" if method == PwpPaymentReceipt.MANUAL else "paid_electronic")
        elif item and item[0] == "UNAPPLIED":
            keys.append("unapplied")
        elif item and item[1] != "REJECTED_AT_APPROVAL":
            keys.append("on_lists")
        else:
            keys.append("not_on_a_list")
        for key in keys:
            out[key]["lines"] += 1
            out[key]["amount"] += amount
    paylists = {}
    for _, paylist_status in status.values():
        paylists[paylist_status] = paylists.get(paylist_status, 0) + 1
    return {**{key: {"lines": value["lines"], "amount": str(value["amount"])} for key, value in out.items()},
            "paylist_statuses": paylists}


class PwpPaymentQuery(graphene.ObjectType):
    pwp_payroll = GenericScalar(batch_id=graphene.UUID(required=True),
                                description="A month's payroll on its way to payment: PAA reviews of its shares, the "
                                            "PAAs' electronic payment lists, payment progress and receipts.")
    pwp_payroll_lines = GenericScalar(batch_id=graphene.UUID(required=True), paa_id=graphene.Int(),
                                      payee_type=graphene.String(), state=graphene.String(), search=graphene.String(),
                                      first=graphene.Int(), offset=graphene.Int())
    pwp_epayment_list = GenericScalar(id=graphene.UUID(required=True),
                                      description="One PAA's electronic payment list with its lines, as prepared.")
    pwp_payment_receipts = GenericScalar(batch_id=graphene.UUID(required=True), paa_id=graphene.Int(),
                                         ids=graphene.List(graphene.UUID), first=graphene.Int(), offset=graphene.Int())

    def resolve_pwp_payroll(self, info, batch_id):
        user = info.context.user
        batch = _open(user, batch_id)
        payments.sync_receipts(batch, user)
        paas = _paas(user, batch)
        stage = payments.payment_stage(batch)
        reviews = [{"id": str(row.pk), "paa": _paa(row.paa), "status": row.status, "payees": row.payees,
                    "amount": str(row.amount), "review": approvals.review(row, user)}
                   for row in batch.reviews.filter(paa_id__in=paas or ()).select_related("paa__parent").order_by("paa__name")]
        lists = [{"id": str(row.pk), "paa": _paa(row.paa), "status": row.status,
                  "with_account": row.with_account, "with_account_amount": str(row.with_account_amount),
                  "without_account": row.without_account, "without_account_amount": str(row.without_account_amount),
                  "review": approvals.review(row, user)}
                 for row in batch.epayment_lists.filter(paa_id__in=paas or ()).select_related("paa__parent").order_by("paa__name")]
        benefits = _lines_in(batch, paas)
        objects = {batch.pk: "Payroll"}
        objects.update({row.pk: f"PAA review · {row.paa.name}" for row in batch.reviews.select_related("paa")})
        objects.update({row.pk: f"Electronic payment list · {row.paa.name}"
                        for row in batch.epayment_lists.select_related("paa")})
        events = PwpWorkflowEvent.objects.filter(object_id__in=list(objects)).select_related("created_by").order_by(
            "-created_at")
        payroll_right = user.has_perms(Config.gql_pwp_payroll_perms)
        return {
            "id": str(batch.pk), "status": batch.status, "stage": stage,
            "programme": {"id": str(batch.programme_id), "code": batch.programme.code, "name": batch.programme.name},
            "year": batch.year, "month": batch.month, "households": batch.households,
            "present_days": batch.present_days, "amount": str(batch.amount), "breakdown": batch.breakdown,
            "payroll": {"id": str(batch.payroll_id), "name": batch.payroll.name, "status": str(batch.payroll.status),
                        "payment_cycle": getattr(batch.payroll.payment_cycle, "code", None)},
            "generated_by": _user_name(batch.created_by), "generated_at": batch.created_at.isoformat(),
            "reviews": reviews, "epayment_lists": lists,
            "progress": _progress(batch, benefits) if stage in ("ACCEPTANCE", "PAYMENT", "PAID") else None,
            "receipts": PwpPaymentReceipt.objects.filter(benefit__in=benefits).count(),
            "payment_module": payments._payment_module() is not None,
            "events": [{"id": str(e.pk), "object": objects.get(e.object_id, ""), "action": e.action, "from_status": e.from_status, "to_status": e.to_status,
                        "comment": e.comment, "by": _user_name(e.created_by), "at": e.created_at.isoformat()}
                       for e in events[:100]],
            "permissions": {
                "payroll": payroll_right,
                "withdraw": payroll_right and batch.status in payments.WITHDRAWABLE,
                "prepare": payroll_right and (batch.status == PwpPayrollBatch.EPAYMENT or (
                    batch.status == PwpPayrollBatch.RETURNED
                    and batch.epayment_lists.filter(status=PwpEpaymentList.RETURNED).exists()
                    and not batch.reviews.exclude(status=PwpPayrollReview.APPROVED).exists())),
                "resend": payroll_right,
                "record": user.has_perms(Config.gql_pwp_payment_record_perms) and stage in ("PAYMENT", "PAID"),
            },
            "channels": list(payments.CHANNELS),
        }

    def resolve_pwp_payroll_lines(self, info, batch_id, paa_id=None, payee_type=None, state=None, search=None,
                                  first=None, offset=None):
        """The payroll's lines, of one PAA or every PAA the user sees. `state`: PAID; TO_RECORD (accepted, not paid
        and not on a live electronic list: to pay outside the lists); ELECTRONIC (on a live list, not yet paid)."""
        from payroll.models import BenefitConsumptionStatus
        user = info.context.user
        batch = _open(user, batch_id)
        first, offset = _page(first, offset)
        paas = _paas(user, batch)
        if paa_id is not None:
            if paas is LEGACY or paa_id not in paas:
                raise PermissionDenied("That PAA lies outside your area.")
            paas = {paa_id}
        benefits = _lines_in(batch, paas)
        if payee_type:
            benefits = benefits.filter(json_ext__payee_type=payee_type)
        if search:
            benefits = benefits.filter(Q(individual__first_name__icontains=search)
                                       | Q(individual__last_name__icontains=search) | Q(code__icontains=search))
        status = payments.electronic_status(batch)
        accepted = payments.payment_stage(batch) in ("PAYMENT", "PAID")

        def electronic(pk):
            item = status.get(str(pk))
            return item if item and item[1] != "REJECTED_AT_APPROVAL" else None

        if state == "PAID":
            benefits = benefits.filter(status=BenefitConsumptionStatus.RECONCILED)
        elif state in ("TO_RECORD", "ELECTRONIC"):
            pending = benefits.exclude(status=BenefitConsumptionStatus.RECONCILED)
            keep = [pk for pk in pending.values_list("pk", flat=True)
                    if (state == "ELECTRONIC") == bool(electronic(pk) and electronic(pk)[0] != "UNAPPLIED")]
            benefits = pending.filter(pk__in=keep)
        total = benefits.count()
        amount = benefits.aggregate(total=Sum("amount"))["total"] or 0
        page = list(benefits.select_related("individual").order_by("json_ext__paa_id", "individual__last_name",
                                                                   "individual__first_name", "code")[offset:offset + first])
        receipts = {row.benefit_id: row for row in PwpPaymentReceipt.objects.filter(benefit__in=page)}
        from location.models import Location
        names = dict(Location.objects.filter(pk__in={payments.line_paa(b) for b in page}).values_list("pk", "name"))
        households = {}
        from .workflow_models import PwpHousehold
        for pk, code in PwpHousehold.objects.filter(pk__in=[(b.json_ext or {}).get("pwp_household_id") for b in page
                                                            if (b.json_ext or {}).get("pwp_household_id")]).values_list(
                "pk", "household__code"):
            households[str(pk)] = code
        rows = []
        for benefit in page:
            ext = benefit.json_ext or {}
            item = electronic(benefit.pk)
            receipt = receipts.get(benefit.pk)
            paid = benefit.status == BenefitConsumptionStatus.RECONCILED
            rows.append({
                "id": str(benefit.pk), "code": benefit.code, "payee": payments._name(benefit.individual),
                "payee_type": ext.get("payee_type", "BENEFICIARY"),
                "household": households.get(str(ext.get("pwp_household_id")), ""), "days": ext.get("days_worked"),
                "amount": str(benefit.amount), "paa": names.get(payments.line_paa(benefit), ""), "paid": paid,
                "electronic": {"item": item[0], "paylist": item[1]} if item else None,
                "receipt": {"id": str(receipt.pk), "number": receipt.number, "method": receipt.method} if receipt else None,
                "recordable": accepted and not paid and not (item and item[0] != "UNAPPLIED"),
            })
        return {"total_count": total, "amount": str(amount), "lines": rows}

    def resolve_pwp_epayment_list(self, info, id):
        user = info.context.user
        epayment = PwpEpaymentList.objects.select_related("paa__parent").get(pk=id)
        batch = _open(user, epayment.batch_id)
        if epayment.paa_id not in (_paas(user, batch) or ()):
            raise PermissionDenied("That PAA lies outside your area.")
        return {"id": str(epayment.pk), "paa": _paa(epayment.paa), "status": epayment.status,
                "programme": batch.programme.code, "programme_name": batch.programme.name, "year": batch.year,
                "month": batch.month, "prepared_at": epayment.updated_at.isoformat(),
                "prepared_by": _user_name(epayment.created_by), "lines": epayment.lines,
                "with_account": epayment.with_account, "with_account_amount": str(epayment.with_account_amount),
                "without_account": epayment.without_account,
                "without_account_amount": str(epayment.without_account_amount),
                "review": approvals.review(epayment, user)}

    def resolve_pwp_payment_receipts(self, info, batch_id, paa_id=None, ids=None, first=None, offset=None):
        user = info.context.user
        batch = _open(user, batch_id)
        payments.sync_receipts(batch, user)
        first, offset = _page(first, offset)
        paas = _paas(user, batch)
        if paa_id is not None:
            if paas is LEGACY or paa_id not in paas:
                raise PermissionDenied("That PAA lies outside your area.")
            paas = {paa_id}
        receipts = PwpPaymentReceipt.objects.filter(batch=batch, benefit__in=_lines_in(batch, paas)).select_related(
            "paa", "created_by")
        if ids:
            receipts = receipts.filter(pk__in=ids)
        total = receipts.count()
        return {"total_count": total,
                "receipts": [payments.receipt_row(row) for row in receipts.order_by("number")[offset:offset + first]]}
