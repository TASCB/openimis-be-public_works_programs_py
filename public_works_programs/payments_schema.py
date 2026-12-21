"""Queries of a month's payroll on its way to payment (SRS FR 3.1.14-3.1.19): see payments.py."""
from decimal import Decimal

import graphene
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from graphene.types.generic import GenericScalar

from . import approvals, payments, reconciliation
from .apps import PublicWorksProgramsConfig as Config
from .workflow import programme_for, scoped, within_user_area
from .workflow_models import (PwpEpaymentList, PwpPaymentCase, PwpPaymentReceipt, PwpPayrollBatch, PwpPayrollReview,
                              PwpProgramme, PwpWorkflowEvent)
from .workflow_schema import _page, _user_name


def _open(user, batch_id):
    if not user or not user.is_authenticated or not (
            user.has_perms(Config.gql_work_attendance_search_perms) or user.has_perms(Config.gql_pwp_payroll_perms)
            or user.has_perms(Config.gql_pwp_reconciliation_perms)):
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
    """Payment reconciliation of the lines (FR 3.1.20): due, paid, outstanding, by state; see reconciliation.py."""
    rows = reconciliation.accounts(batch, benefits).values()
    status = payments.electronic_status(batch)
    paylists = {}
    for _, paylist_status in status.values():
        paylists[paylist_status] = paylists.get(paylist_status, 0) + 1
    return {**reconciliation.totals(rows), "paylist_statuses": paylists}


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

    pwp_payment_cases = GenericScalar(
        status=graphene.String(), kind=graphene.String(), programme_id=graphene.UUID(), search=graphene.String(),
        first=graphene.Int(), offset=graphene.Int(),
        description="Unpaid and underpaid payment cases (SRS FR 3.1.20) across the payrolls of the programmes and PAAs "
                    "this user sees, newest first, each with its payroll; `counts` has the number in each status.")

    def resolve_pwp_payment_cases(self, info, status=None, kind=None, programme_id=None, search=None, first=None,
                                  offset=None):
        user = info.context.user
        if not user or not user.is_authenticated or not (
                user.has_perms(Config.gql_pwp_reconciliation_perms) or user.has_perms(Config.gql_pwp_payment_case_perms)):
            raise PermissionDenied("You do not have permission for this PWP operation.")
        first, offset = _page(first, offset)
        cases = PwpPaymentCase.objects.filter(batch__programme__in=scoped(PwpProgramme.objects.all(), user))
        # as on a payroll's page: TMU (the payroll right) sees every PAA, others the PAAs in their area
        if not user.has_perms(Config.gql_pwp_payroll_perms):
            from location.models import Location
            paas = Location.objects.filter(pk__in=cases.exclude(paa=None).values("paa_id").distinct()).select_related(
                "parent__parent__parent")
            cases = cases.filter(paa_id__in=[paa.pk for paa in paas if within_user_area(user, [paa])])
        if programme_id:
            cases = cases.filter(batch__programme_id=programme_id)
        if kind:
            cases = cases.filter(kind=kind)
        if search:
            cases = cases.filter(Q(benefit__code__icontains=search) | Q(benefit__individual__first_name__icontains=search)
                                 | Q(benefit__individual__last_name__icontains=search) | Q(paa__name__icontains=search))
        counts = {row["status"]: row["n"] for row in cases.values("status").annotate(n=Count("id"))}
        if status:
            cases = cases.filter(status=status)
        total = cases.count()
        page = cases.select_related("batch__programme", "benefit__individual", "paa", "receipt", "created_by").order_by(
            "-created_at", "pk")[offset:offset + first]
        programmes = scoped(PwpProgramme.objects.filter(is_active=True), user).order_by("name")
        return {"total_count": total, "counts": counts,
                "cases": [dict(reconciliation.case_row(case, user),
                               payroll={"id": str(case.batch_id), "year": case.batch.year, "month": case.batch.month,
                                        "programme": case.batch.programme.code}) for case in page],
                "programmes": [{"id": str(row.pk), "code": row.code, "name": row.name} for row in programmes]}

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
        sees_cases = user.has_perms(Config.gql_pwp_reconciliation_perms) or user.has_perms(
            Config.gql_pwp_payment_case_perms)
        cases = list(batch.payment_cases.filter(benefit__in=benefits).select_related(
            "benefit__individual", "paa", "receipt", "created_by").order_by("-created_at")) if sees_cases else []
        objects.update({case.pk: f"Payment case · {case.benefit.code}" for case in cases})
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
            "cases": [reconciliation.case_row(case, user) for case in cases],
            "reasons": [[code, label] for code, label in reconciliation.reasons().items()],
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
                "record_case": user.has_perms(Config.gql_pwp_payment_case_perms) and reconciliation.accepted(batch),
                "reconciliation": sees_cases,
            },
            "channels": list(payments.CHANNELS),
        }

    def resolve_pwp_payroll_lines(self, info, batch_id, paa_id=None, payee_type=None, state=None, search=None,
                                  first=None, offset=None):
        """The payroll's lines, of one PAA or every PAA the user sees. `state`: PAID; TO_RECORD (accepted, not paid
        and not on a live electronic list: to pay outside the lists); ELECTRONIC (on a live list, not yet paid)."""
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
        lines = reconciliation.accounts(batch, benefits)
        if state == "TO_RECORD":
            keep = [pk for pk, row in lines.items() if row["payable"]]
        elif state:
            keep = [pk for pk, row in lines.items() if row["state"] in state.split(",")]
        else:
            keep = list(lines)
        benefits = benefits.filter(pk__in=keep)
        total = len(keep)
        amount = sum((lines[pk]["due"] for pk in keep), Decimal(0))
        outstanding = sum((lines[pk]["outstanding"] for pk in keep), Decimal(0))
        page = list(benefits.select_related("individual").order_by("json_ext__paa_id", "individual__last_name",
                                                                   "individual__first_name", "code")[offset:offset + first])
        receipts = {}
        for receipt in PwpPaymentReceipt.objects.filter(benefit__in=page).order_by("number"):
            receipts.setdefault(receipt.benefit_id, []).append(receipt)
        from location.models import Location
        names = dict(Location.objects.filter(pk__in={payments.line_paa(b) for b in page}).values_list("pk", "name"))
        households = {}
        from .workflow_models import PwpHousehold
        for pk, code in PwpHousehold.objects.filter(pk__in=[(b.json_ext or {}).get("pwp_household_id") for b in page
                                                            if (b.json_ext or {}).get("pwp_household_id")]).values_list(
                "pk", "household__code"):
            households[str(pk)] = code
        may_record = user.has_perms(Config.gql_pwp_payment_case_perms)
        rows = []
        for benefit in page:
            ext = benefit.json_ext or {}
            line = lines[benefit.pk]
            item = line["electronic"]
            case = line["case"]
            rows.append({
                "id": str(benefit.pk), "code": benefit.code, "payee": payments._name(benefit.individual),
                "payee_type": ext.get("payee_type", "BENEFICIARY"),
                "household": households.get(str(ext.get("pwp_household_id")), ""), "days": ext.get("days_worked"),
                "amount": str(benefit.amount), "paa": names.get(payments.line_paa(benefit), ""),
                "state": line["state"], "paid": str(line["paid"]), "outstanding": str(line["outstanding"]),
                "electronic": {"item": item[0], "paylist": item[1]} if item and item[1] != "REJECTED_AT_APPROVAL" else None,
                "receipts": [{"id": str(r.pk), "number": r.number, "method": r.method, "amount": str(r.amount)}
                             for r in receipts.get(benefit.pk, [])],
                "case": {"id": str(case.pk), "kind": case.kind, "status": case.status} if case else None,
                "recordable": line["payable"],
                "case_allowed": may_record and line["case_allowed"],
            })
        return {"total_count": total, "amount": str(amount), "outstanding": str(outstanding), "lines": rows}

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
