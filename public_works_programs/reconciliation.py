"""Payment reconciliation (SRS FR 3.1.20, 3.1.21): what each payroll line was due, what was paid on it, and why
not, recorded as unpaid and underpaid cases, and the subproject payment reconciliation report.

A line's account, once its payroll is accepted for payment:
    due          the line's amount
    paid         what its receipts cover (a settled transfer covers the line; a payment by hand what was paid),
                 less the shortfall of an approved underpaid case on a line recorded paid before it (`paid_before`)
    outstanding  due - paid
and its state, one of:
    PAID          nothing outstanding
    UNDERPAID     an approved underpaid case, its balance outstanding
    UNPAID        an approved unpaid case
    UNDER_REVIEW  a case awaiting review, or returned to its maker
    ELECTRONIC    on an electronic list, the payment module not yet reporting it
    RETURNED      the provider returned the transfer unpaid (unapplied)
    OUTSTANDING   accepted, nothing paid or recorded
    NOT_ACCEPTED  the payroll is not accepted for payment yet
The payment module's records are read, never changed: its settled transfers give the electronic receipts
(payments.sync_receipts) and its returns the RETURNED state.
"""
import datetime
from collections import OrderedDict
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count

from . import approvals
from .apps import PublicWorksProgramsConfig as Config
from .workflow_models import (PwpDailyAttendance, PwpMuster, PwpPaymentCase, PwpPaymentReceipt, PwpPayrollBatch,
                              PwpStaffAttendance)

ZERO = Decimal(0)
CENT = Decimal("0.01")
STATES = ("PAID", "UNDERPAID", "UNPAID", "UNDER_REVIEW", "ELECTRONIC", "RETURNED", "OUTSTANDING", "NOT_ACCEPTED")
ACTIONS = {
    "record_payment_case": "gql_pwp_payment_case_perms",
    "resubmit_payment_case": "gql_pwp_payment_case_perms",
    "cancel_payment_case": "gql_pwp_payment_case_perms",
    # who signs a review step is the flow's business; the reviewer must see the line's PAA
    "review_payment_case": "gql_pwp_reconciliation_perms",
}


def reasons():
    return OrderedDict((str(code), str(label)) for code, label in (Config.pwp_payment_case_reasons or []))


def execute(user, action, data):
    if action == "record_payment_case":
        return record_case(user, data)
    if action == "resubmit_payment_case":
        return resubmit_case(user, data)
    if action == "cancel_payment_case":
        return cancel_case(user, data)
    if action == "review_payment_case":
        return review_case(user, data)
    raise ValidationError("Unknown reconciliation action.")


# --- a line's account ------------------------------------------------------------------------------------------

def accepted(batch):
    """The payroll is accepted for payment: lines can be paid, and recorded unpaid or underpaid."""
    return batch.status == PwpPayrollBatch.ACCEPTANCE and str(batch.payroll.status) in ("APPROVE_FOR_PAYMENT",
                                                                                         "RECONCILED")


def accounts(batch, benefits=None, sync=True):
    """{benefit id: account} for the batch's lines (or these of them); see the module docstring. `sync=False` reads
    the receipts as they are, without first receipting transfers the payment module settled meanwhile."""
    from . import payments
    is_accepted = accepted(batch)
    if is_accepted and sync:
        payments.sync_receipts(batch)  # settled transfers first, so what they paid is counted (idempotent)
    benefits = list((benefits if benefits is not None else payments.batch_benefits(batch)).values_list("pk", "amount"))
    ids = [pk for pk, _ in benefits]
    covered, electronic_covered = {}, {}
    for benefit_id, method, covers in PwpPaymentReceipt.objects.filter(benefit_id__in=ids).values_list(
            "benefit_id", "method", "covers"):
        covered[benefit_id] = covered.get(benefit_id, ZERO) + covers
        if method == PwpPaymentReceipt.ELECTRONIC:
            electronic_covered[benefit_id] = electronic_covered.get(benefit_id, ZERO) + covers
    cases = {}
    for case in PwpPaymentCase.objects.filter(benefit_id__in=ids).exclude(status=PwpPaymentCase.CANCELLED).order_by(
            "created_at"):
        cases.setdefault(case.benefit_id, []).append(case)
    electronic = payments.electronic_status(batch)
    result = {}
    for pk, due in benefits:
        line_cases = cases.get(pk, [])
        open_case = next((case for case in line_cases if case.status in PwpPaymentCase.OPEN), None)
        deducted = sum((case.shortfall for case in line_cases if case.kind == PwpPaymentCase.UNDERPAID and case.paid_before
                        and case.status in (PwpPaymentCase.APPROVED, PwpPaymentCase.RESOLVED)), ZERO)
        paid = min(max(covered.get(pk, ZERO) - deducted, ZERO), due)
        outstanding = due - paid
        item = electronic.get(str(pk))
        pending = bool(item and item[0] == "PENDING" and item[1] != "REJECTED_AT_APPROVAL")
        if not is_accepted:
            state = "NOT_ACCEPTED"
        elif open_case and open_case.status != PwpPaymentCase.APPROVED:
            state = "UNDER_REVIEW"
        elif outstanding <= 0:
            state = "PAID"
        elif open_case:
            state = open_case.kind
        elif pending:
            state = "ELECTRONIC"
        elif item and item[0] == "UNAPPLIED":
            state = "RETURNED"
        else:
            state = "OUTSTANDING"
        # a shortfall recorded on a paid line is taken off the transfers first (the provider paid less)
        paid_electronic = min(max(electronic_covered.get(pk, ZERO) - deducted, ZERO), paid)
        result[pk] = {
            "due": due, "paid": paid, "outstanding": outstanding, "state": state, "case": open_case,
            "paid_electronic": paid_electronic, "paid_manual": paid - paid_electronic,
            "pending_electronic": pending, "electronic": item,
            # payable by hand now: accepted, something outstanding, not awaiting the payment module or a review
            "payable": is_accepted and outstanding > 0 and not pending and state != "UNDER_REVIEW",
            # a case may be recorded: accepted, no open case, not awaiting the payment module
            "case_allowed": is_accepted and open_case is None and not pending and (outstanding > 0 or paid > 0),
        }
    return result


def totals(rows):
    """Counts and amounts by state, and due, paid and outstanding, of a set of line accounts."""
    out = {"lines": 0, "due": ZERO, "paid": ZERO, "outstanding": ZERO, "paid_electronic": ZERO, "paid_manual": ZERO,
           "shortfall": ZERO}
    states = {state: {"lines": 0, "amount": ZERO} for state in STATES}
    for row in rows:
        out["lines"] += 1
        for key in ("due", "paid", "outstanding", "paid_electronic", "paid_manual"):
            out[key] += row[key]
        states[row["state"]]["lines"] += 1
        states[row["state"]]["amount"] += row["outstanding"] if row["state"] != "PAID" else row["paid"]
        if row["state"] == "UNDERPAID":
            out["shortfall"] += row["outstanding"]
    return {**{key: (str(value) if isinstance(value, Decimal) else value) for key, value in out.items()},
            "states": {state: {"lines": value["lines"], "amount": str(value["amount"])} for state, value in states.items()}}


# --- cases -----------------------------------------------------------------------------------------------------

def _line(user, batch_id, benefit_id):
    from . import payments
    batch = payments._batch(user, batch_id)
    benefit = payments.batch_benefits(batch).select_for_update(of=("self",)).select_related("individual").filter(
        pk=benefit_id).first()
    if benefit is None:
        raise ValidationError("That line is not in this payroll.")
    return batch, benefit


def _within(user, case_or_paa):
    from .workflow import within_user_area
    paa = getattr(case_or_paa, "paa", case_or_paa)
    if paa is not None and not within_user_area(user, [paa]):
        raise PermissionDenied(f"{paa.name} lies outside your area.")


def _validate(account, data, kind, benefit):
    """The case's fields from `data`, checked against the line's account now."""
    from . import payments
    if kind not in (PwpPaymentCase.UNPAID, PwpPaymentCase.UNDERPAID):
        raise ValidationError("Choose unpaid or underpaid.")
    reason = str(data.get("reason") or "").strip()
    if reason not in reasons():
        raise ValidationError("Choose why it was not paid in full.")
    note = str(data.get("note") or "").strip()
    if reason == "OTHER" and not note:
        raise ValidationError("Explain the reason.")
    fields = {"kind": kind, "reason": reason, "note": note, "amount_due": account["due"], "amount_paid": ZERO,
              "paid_before": False, "reference": "", "paid_on": None, "channel": ""}
    if kind == PwpPaymentCase.UNPAID:
        if account["paid"] > 0:
            raise ValidationError(f"{payments._name(benefit.individual)} was paid TZS {account['paid']}: record it as "
                                  f"underpaid.")
        fields["shortfall"] = account["due"]
        return fields
    try:
        amount_paid = Decimal(str(data.get("amount_paid"))).quantize(CENT)
    except Exception:
        raise ValidationError("Enter the amount the payee received.")
    if account["paid"] > 0:
        # recorded paid, electronically or by hand: the payee got less than the receipts say
        if not 0 <= amount_paid < account["paid"]:
            raise ValidationError(f"The amount received must be less than the TZS {account['paid']} recorded paid.")
        # the shortfall is what the receipts overstate; any balance not yet paid stays outstanding as before
        fields.update(paid_before=True, amount_paid=amount_paid, shortfall=account["paid"] - amount_paid)
        return fields
    # paid in part by hand now: how, when and the reference, as any payment by hand
    if not 0 < amount_paid < account["due"]:
        raise ValidationError(f"The amount paid must be more than 0 and less than the TZS {account['due']} due.")
    channel = str(data.get("channel") or "").strip()
    if channel not in payments.CHANNELS:
        raise ValidationError(f"Choose how it was paid: {', '.join(payments.CHANNELS)}.")
    reference = str(data.get("reference") or "").strip()
    if not reference:
        raise ValidationError("Enter the payment reference (voucher, cheque or transaction number).")
    try:
        paid_on = datetime.date.fromisoformat(str(data.get("paid_on")))
    except ValueError:
        raise ValidationError("Enter the date it was paid.")
    if paid_on > payments.today():
        raise ValidationError("A payment cannot be recorded in the future.")
    fields.update(amount_paid=amount_paid, shortfall=account["due"] - amount_paid, channel=channel, reference=reference,
                  paid_on=paid_on)
    return fields


def record_case(user, data):
    """FR 3.1.20: record a line as unpaid or underpaid, with the reason; it goes for review (PAA, then TMU)."""
    from location.models import Location
    from .workflow import event
    batch, benefit = _line(user, data["id"], data["benefit_id"])
    account = accounts(batch, type(benefit).objects.filter(pk=benefit.pk))[benefit.pk]
    if not accepted(batch):
        raise ValidationError("Unpaid and underpaid payments are recorded once the payroll is accepted for payment.")
    if account["case"] is not None:
        raise ValidationError("This line already has an unpaid or underpaid case.")
    if account["pending_electronic"]:
        raise ValidationError("This line is on an electronic list the payment module has not reported on yet.")
    fields = _validate(account, data, str(data.get("kind") or ""), benefit)
    paa_id = (benefit.json_ext or {}).get("paa_id")
    paa = Location.objects.filter(pk=paa_id).first() if paa_id else None
    _within(user, paa)
    case = PwpPaymentCase(created_by=user, batch=batch, benefit=benefit, paa=paa, **fields)
    approvals.start_review(user, case)
    case.save()
    event(user, case, "record_payment_case", comment=_describe(case))
    return {"id": str(case.pk), "status": case.status}


def _case(user, pk):
    from . import payments
    case = PwpPaymentCase.objects.select_for_update(of=("self",)).select_related("batch", "benefit__individual", "paa").get(pk=pk)
    payments._batch(user, case.batch_id)
    return case


def resubmit_case(user, data):
    """A returned case, corrected by its maker, goes for review again."""
    from .workflow import event
    case = _case(user, data["case_id"])
    if case.status != PwpPaymentCase.RETURNED:
        raise ValidationError("Only a returned case can be corrected and sent again.")
    if case.created_by_id != user.pk:
        raise PermissionDenied("Only whoever recorded the case corrects it.")
    # its account without this case, so the correction is checked as a new record would be
    PwpPaymentCase.objects.filter(pk=case.pk).update(status=PwpPaymentCase.CANCELLED)
    account = accounts(case.batch, type(case.benefit).objects.filter(pk=case.benefit_id))[case.benefit_id]
    fields = _validate(account, {**{"reason": case.reason, "note": case.note, "amount_paid": case.amount_paid,
                                    "channel": case.channel, "reference": case.reference, "paid_on": case.paid_on},
                                 **{key: value for key, value in data.items() if key not in ("case_id", "kind")}},
                       case.kind, case.benefit)
    for key, value in fields.items():
        setattr(case, key, value)
    approvals.start_review(user, case)
    case.save()
    event(user, case, "resubmit_payment_case", PwpPaymentCase.RETURNED, _describe(case))
    return {"id": str(case.pk), "status": case.status}


def cancel_case(user, data):
    from .workflow import event
    case = _case(user, data["case_id"])
    if case.status not in (PwpPaymentCase.IN_REVIEW, PwpPaymentCase.RETURNED):
        raise ValidationError("Only a case under review or returned can be cancelled.")
    if case.created_by_id != user.pk:
        raise PermissionDenied("Only whoever recorded the case cancels it.")
    reason = str(data.get("reason") or "").strip()
    if not reason:
        raise ValidationError("Explain why the case is cancelled.")
    approvals.cancel_open(user, case)
    previous, case.status = case.status, PwpPaymentCase.CANCELLED
    case.save(update_fields=["status", "updated_at"])
    event(user, case, "cancel_payment_case", previous, reason)
    return {"id": str(case.pk), "status": case.status}


def review_case(user, data):
    case = _case(user, data["case_id"])
    _within(user, case)
    case = approvals.decide(user, case, data.get("decision"), data.get("comment"))
    return {"id": str(case.pk), "status": case.status}


def after_case_review(case):
    """Called by approvals.sync once a case is decided, here or in the approvals inbox: an approved part payment by
    hand gets its receipt."""
    from . import payments
    if case.status != PwpPaymentCase.APPROVED or case.kind != PwpPaymentCase.UNDERPAID or case.paid_before \
            or case.receipt_id:
        return
    receipt = payments._issue(case.created_by, case.batch, case.benefit, method=PwpPaymentReceipt.MANUAL,
                              amount=case.amount_paid, covers=case.amount_paid, paid_at=payments.at_noon(case.paid_on),
                              reference=case.reference, channel=case.channel)
    PwpPaymentCase.objects.filter(pk=case.pk).update(receipt=receipt)


def resolve(user, benefit_ids):
    """The lines' balances were paid: their approved cases are resolved."""
    from .payments import now
    from .workflow_models import PwpWorkflowEvent
    for case in PwpPaymentCase.objects.filter(benefit_id__in=benefit_ids, status=PwpPaymentCase.APPROVED):
        PwpPaymentCase.objects.filter(pk=case.pk).update(status=PwpPaymentCase.RESOLVED, resolved_at=now())
        PwpWorkflowEvent.objects.create(created_by=user, object_id=case.pk, action="resolve_payment_case",
                                        from_status=PwpPaymentCase.APPROVED, to_status=PwpPaymentCase.RESOLVED,
                                        comment="The balance was paid")


def _describe(case):
    what = "Unpaid" if case.kind == PwpPaymentCase.UNPAID else f"Underpaid: TZS {case.amount_paid} received"
    return f"{what}, TZS {case.shortfall} short. {reasons().get(case.reason, case.reason)}" + (
        f": {case.note}" if case.note else "")


def case_row(case, user, account=None):
    from . import payments
    ext = case.benefit.json_ext or {}
    return {"id": str(case.pk), "kind": case.kind, "status": case.status, "benefit_id": str(case.benefit_id),
            "line": case.benefit.code, "payee": payments._name(case.benefit.individual),
            "payee_type": ext.get("payee_type", "BENEFICIARY"), "paa": case.paa.name if case.paa_id else "",
            "amount_due": str(case.amount_due), "amount_paid": str(case.amount_paid), "shortfall": str(case.shortfall),
            "paid_before": case.paid_before, "reason": case.reason, "reason_label": reasons().get(case.reason, case.reason),
            "note": case.note, "reference": case.reference, "channel": case.channel,
            "paid_on": case.paid_on.isoformat() if case.paid_on else None,
            "receipt": case.receipt.number if case.receipt_id else None,
            "recorded_by": case.created_by.username if case.created_by_id else "",
            "recorded_at": case.created_at.isoformat(), "mine": case.created_by_id == user.pk,
            "review": approvals.review(case, user)}


# --- FR 3.1.21: subproject payment reconciliation report -------------------------------------------------------

def muster_shares(batch):
    """{benefit id: {muster id: amount}}: what each line earned on each muster roll, from the attendance (households)
    and the committee and LSP attendance, at each roll's rates. A line pays several rolls when the household or
    person worked on several subprojects that month."""
    from . import payments
    musters = {muster.pk: muster for muster in PwpMuster.objects.filter(payroll_id=batch.payroll_id)}
    lines = list(payments.batch_benefits(batch).values("pk", "json_ext", "individual_id"))
    by_household = {str((line["json_ext"] or {}).get("pwp_household_id")): line["pk"] for line in lines
                    if (line["json_ext"] or {}).get("payee_type", "BENEFICIARY") == "BENEFICIARY"}
    by_person = {((line["json_ext"] or {}).get("payee_type"), line["individual_id"]): line["pk"] for line in lines
                 if (line["json_ext"] or {}).get("payee_type") in ("CMC", "LSP")}
    shares = {}
    for row in PwpDailyAttendance.objects.filter(muster_id__in=list(musters), present=True).values(
            "enrollment_id", "muster_id").annotate(days=Count("id")):
        line = by_household.get(str(row["enrollment_id"]))
        if line:
            amount = row["days"] * musters[row["muster_id"]].daily_wage
            shares.setdefault(line, {})[row["muster_id"]] = shares.get(line, {}).get(row["muster_id"], ZERO) + amount
    for row in PwpStaffAttendance.objects.filter(muster_id__in=list(musters), present=True).values(
            "kind", "individual_id", "muster_id").annotate(days=Count("id")):
        line = by_person.get((row["kind"], row["individual_id"]))
        muster = musters[row["muster_id"]]
        rate = muster.cmc_daily_wage if row["kind"] == "CMC" else muster.lsp_daily_wage
        if line and rate is not None:
            shares.setdefault(line, {})[row["muster_id"]] = shares.get(line, {}).get(row["muster_id"], ZERO) + row["days"] * rate
    return shares, musters


RECONCILE_KEYS = ("due", "paid_electronic", "paid_manual", "paid", "underpaid_amount", "unpaid_amount",
                  "under_review_amount", "awaiting_amount", "outstanding")


def paid_by_muster(batch):
    """{muster id: (due, paid)}: each muster roll's share of the payroll, and how much of it was actually paid. A line
    is shared between the rolls it was earned on in proportion to what it earned on each (as in the report)."""
    if not accepted(batch):
        return {}
    shares, _ = muster_shares(batch)
    out = {}
    for benefit_id, account in accounts(batch, sync=False).items():
        earned = shares.get(benefit_id) or {}
        total = sum(earned.values(), ZERO)
        for muster_id, amount in earned.items():
            if total <= 0:
                continue
            due, paid = out.get(muster_id, (ZERO, ZERO))
            out[muster_id] = (due + account["due"] * amount / total, paid + account["paid"] * amount / total)
    return out


def subproject_reconciliation(user, filters):
    """FR 3.1.21: per subproject and month, what was due, paid (electronically, by hand), underpaid, unpaid, under
    review, awaiting payment and outstanding. A line paying several subprojects is shared between them in proportion
    to what it earned on each. Only subprojects in the user's area (and the chosen filters) are reported."""
    from . import payments
    from .reports import Places, _period, _spds, col, _money
    if not user.has_perms(Config.gql_pwp_reconciliation_perms):
        raise PermissionDenied("You do not have permission to see payment reconciliation.")
    year, month = _period(filters)
    spds = {spd.pk: spd for spd in _spds(user, filters).select_related("location__parent__parent__parent", "sector",
                                                                        "programme")}
    batches = PwpPayrollBatch.objects.filter(year=year, month=month, payroll__pwp_musters__spd_id__in=list(spds)).distinct() \
        .select_related("programme", "payroll")
    places = Places()
    rows, by_reason = OrderedDict(), OrderedDict()
    for batch in batches:
        payments.sync_receipts(batch, user)
        shares, musters = muster_shares(batch)
        lines = accounts(batch)
        for benefit_id, account in lines.items():
            earned = shares.get(benefit_id) or {}
            total = sum(earned.values(), ZERO)
            for muster_id, amount in earned.items():
                spd = spds.get(musters[muster_id].spd_id)
                if spd is None or total <= 0:
                    continue
                part = amount / total
                row = rows.get(spd.pk)
                if row is None:
                    row = rows[spd.pk] = dict(places.of(spd.location), subproject=spd.name,
                                              sector=spd.sector.name if spd.sector_id else "",
                                              programme=batch.programme.code, payees=0, underpaid=0, unpaid=0,
                                              under_review=0, **{key: ZERO for key in RECONCILE_KEYS})
                row["payees"] += 1
                row["due"] += account["due"] * part
                row["paid_electronic"] += account["paid_electronic"] * part
                row["paid_manual"] += account["paid_manual"] * part
                row["paid"] += account["paid"] * part
                row["outstanding"] += account["outstanding"] * part
                state = account["state"]
                if state == "UNDERPAID":
                    row["underpaid"] += 1
                    row["underpaid_amount"] += account["outstanding"] * part
                elif state == "UNPAID":
                    row["unpaid"] += 1
                    row["unpaid_amount"] += account["outstanding"] * part
                elif state == "UNDER_REVIEW":
                    row["under_review"] += 1
                    row["under_review_amount"] += account["outstanding"] * part
                elif state != "PAID":
                    row["awaiting_amount"] += account["outstanding"] * part
                case = account["case"]
                if case is not None and case.status == PwpPaymentCase.APPROVED:
                    key = (case.kind, case.reason)
                    entry = by_reason.setdefault(key, {"kind": case.kind, "reason": reasons().get(case.reason, case.reason),
                                                       "cases": 0, "amount": ZERO})
                    entry["cases"] += 1
                    entry["amount"] += account["outstanding"] * part
    result = []
    for row in sorted(rows.values(), key=lambda r: (r["region"], r["paa"], r["ward"], r["village"], r["subproject"])):
        result.append({key: (str(value.quantize(CENT)) if isinstance(value, Decimal) else value)
                       for key, value in row.items()})
    sums = {key: sum((Decimal(row[key]) for row in result), ZERO) for key in RECONCILE_KEYS}
    counts = {key: sum(row[key] for row in result) for key in ("payees", "underpaid", "unpaid", "under_review")}
    return {
        "columns": [col("region", "Region"), col("paa", "PAA"), col("subproject", "Subproject"), col("sector", "Sector"),
                    col("programme", "Programme"), col("payees", "Payees", "number"), col("due", "Due", "money"),
                    col("paid_electronic", "Paid electronically", "money"), col("paid_manual", "Paid by hand", "money"),
                    col("paid", "Paid", "money"), col("underpaid", "Underpaid", "number"),
                    col("underpaid_amount", "Underpaid balance", "money"), col("unpaid", "Unpaid", "number"),
                    col("unpaid_amount", "Unpaid amount", "money"), col("under_review", "Cases under review", "number"),
                    col("under_review_amount", "Under review", "money"),
                    col("awaiting_amount", "Awaiting payment", "money"), col("outstanding", "Outstanding", "money")],
        "rows": result, "truncated": False,
        "totals": _money({**sums, **counts}),
        "summary": {"title": "Approved unpaid and underpaid cases by reason",
                    "columns": [col("kind", "Case", "status"), col("reason", "Reason"), col("cases", "Lines", "number"),
                                col("amount", "Outstanding", "money")],
                    "rows": [{**entry, "amount": str(entry["amount"].quantize(CENT))} for entry in by_reason.values()]},
    }
