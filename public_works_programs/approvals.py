"""Public Works reviews run on the generic approval engine (`approval` module).

Subprojects, participant lists, muster rolls and participant changes each have a flow (see FLOWS). An administrator
sets each flow's steps under Approvals -> Flow configuration: how many, their names, the right (and optionally the
role or group) that signs each one, and whether the requester may sign or one person may sign two steps. By default
every flow is PAA review then TMU review, signed by two different people.

A record under review has status IN_REVIEW and the id of its open approval request. Decisions go through the
engine, which checks who may sign and creates the approvers' Tasks inbox entries; `sync` then brings the record in
line with the request (approved, returned, still in review), whether the decision was taken on a Public Works page or
in the generic Approvals / Tasks inbox (see `on_engine_decision`, bound in signals.py).
"""
import logging
import uuid

from django.core.exceptions import ValidationError
from django.utils import timezone

logger = logging.getLogger(__name__)

IN_REVIEW = "IN_REVIEW"
DEFAULT_STEPS = [
    {"code": "PAA", "label": "PAA review", "required_right": "215010"},
    {"code": "TMU", "label": "TMU review", "required_right": "215011"},
]
# kind -> (flow code, flow name, model name)
FLOWS = {
    "spd": ("PWP_SPD_APPROVAL", "Public Works — subproject approval", "PwpSpd"),
    "list": ("PWP_PARTICIPANT_LIST_APPROVAL", "Public Works — participant list approval", "PwpParticipantList"),
    "muster": ("PWP_MUSTER_APPROVAL", "Public Works — muster roll approval", "PwpMuster"),
    "change": ("PWP_PARTICIPANT_CHANGE_APPROVAL", "Public Works — participant exit or replacement", "PwpParticipantChange"),
    "cmc": ("PWP_CMC_APPROVAL", "Public Works — community management committee", "PwpCmc"),
    "completion": ("PWP_COMPLETION_APPROVAL", "Public Works — subproject completion report", "PwpCompletionReport"),
    "payroll": ("PWP_PAYROLL_APPROVAL", "Public Works — PAA review of a payroll", "PwpPayrollReview"),
    "epayment": ("PWP_EPAYMENT_APPROVAL", "Public Works — PAA electronic payment list", "PwpEpaymentList"),
    "case": ("PWP_PAYMENT_CASE_APPROVAL", "Public Works — unpaid or underpaid payment", "PwpPaymentCase"),
}
# Flows whose default steps are not PAA then TMU: payments are reviewed in the PAA (SRS FR 3.1.14, 3.1.18), and TMU,
# who generated the payroll and prepared the lists, may not sign them
FLOW_DEFAULTS = {
    "payroll": {"steps": [{"code": "PAA", "label": "PAA review", "required_right": "215010"}],
                "enforce_requester_not_approver": True},
    "epayment": {"steps": [{"code": "PAA", "label": "PAA review", "required_right": "215010"},
                           {"code": "PAA_APPROVAL", "label": "PAA approval", "required_right": "215047"}],
                 "enforce_requester_not_approver": True},
    # an unpaid or underpaid case (SRS FR 3.1.20): PAA then TMU, as other records, never by whoever recorded it
    "case": {"enforce_requester_not_approver": True},
}
DOMAIN_PREFIX = "public_works_programs."
WHAT = {"spd": "subproject", "list": "participant list", "muster": "muster roll", "change": "change",
        "cmc": "committee", "completion": "completion report", "payroll": "payroll share",
        "epayment": "electronic payment list", "case": "unpaid or underpaid case"}


def kind_of(obj):
    name = obj.__class__.__name__
    return next(kind for kind, (_, _, model) in FLOWS.items() if model == name)


def _engine():
    from approval.models import ApprovalFlow, ApprovalRequest
    from approval.services import ApprovalService
    return ApprovalFlow, ApprovalRequest, ApprovalService


def open_request(obj):
    if not getattr(obj, "approval_request", None):
        return None
    _, ApprovalRequest, _ = _engine()
    return ApprovalRequest.objects.filter(pk=obj.approval_request, status="PENDING", is_deleted=False).first()


def _summary(obj):
    kind = kind_of(obj)
    if kind == "spd":
        return {"what": "Subproject", "name": obj.name}
    if kind == "list":
        return {"what": "Participant list", "name": obj.spd.name}
    if kind == "muster":
        return {"what": "Muster roll", "name": f"{obj.spd.name} {obj.year}-{obj.month:02d}"}
    if kind == "cmc":
        return {"what": "Community management committee", "name": obj.name, "subproject": obj.spd.name}
    if kind == "completion":
        return {"what": "Subproject completion report", "name": obj.spd.name, "outcome": obj.outcome}
    if kind == "case":
        batch = obj.batch
        return {"what": "Unpaid payment" if obj.kind == "UNPAID" else "Underpaid payment",
                "name": f"{batch.programme.code} {batch.year}-{batch.month:02d} · {obj.benefit.code}",
                "shortfall": str(obj.shortfall), "reason": obj.reason}
    if kind in ("payroll", "epayment"):
        batch = obj.batch
        return {"what": "PAA payroll review" if kind == "payroll" else "PAA electronic payment list",
                "name": f"{batch.programme.code} {batch.year}-{batch.month:02d} · {obj.paa.name}"}
    person = obj.participant.individual
    return {"what": "Participant exit or replacement", "name": f"{person.first_name} {person.last_name}",
            "subproject": obj.participant_list.spd.name}


def start_review(user, obj):
    """Send the record for review: any earlier open request is cancelled and a new one starts at the first step."""
    cancel_open(user, obj)
    _, _, ApprovalService = _engine()
    code = FLOWS[kind_of(obj)][0]
    result = ApprovalService(user).request_approval(obj, code, summary=_summary(obj))
    if not result.get("success"):
        raise ValidationError(f"The {code} approval flow is not available ({result.get('detail') or result.get('message')}). "
                              f"An administrator must activate it under Approvals → Flow configuration.")
    obj.approval_request = uuid.UUID(result["data"]["id"])
    obj.status = IN_REVIEW


def _start_legacy(obj):
    """A record sent for review before reviews ran on the engine: open its request now, on behalf of whoever sent it,
    and record the PAA signature it already had."""
    _, ApprovalRequest, ApprovalService = _engine()
    code = FLOWS[kind_of(obj)][0]
    result = ApprovalService(obj.created_by).request_approval(obj, code, summary=_summary(obj))
    if not result.get("success"):
        raise ValidationError(f"The {code} approval flow is not available. An administrator must activate it under "
                              f"Approvals → Flow configuration.")
    obj.approval_request = uuid.UUID(result["data"]["id"])
    obj.save(update_fields=["approval_request", "updated_at"])
    request = ApprovalRequest.objects.get(pk=obj.approval_request)
    signed = getattr(obj, "paa_approved_by", None)
    first = request.steps.filter(order=1, is_deleted=False).first()
    if signed is not None and first is not None and request.steps.filter(is_deleted=False).count() > 1:
        ApprovalService(signed).approve(request.pk, first.pk, comment="PAA approval recorded before reviews moved to the approval engine")
        request.refresh_from_db()
    return request


def _legacy_review(obj, user):
    """A record in review that has no engine request yet: its steps as the flow defines them."""
    ApprovalFlow, _, _ = _engine()
    flow = ApprovalFlow.objects.filter(code=FLOWS[kind_of(obj)][0], is_deleted=False).first()
    if flow is None:
        return None
    from .workflow_schema import _user_name
    configured = (flow.config or {}).get("steps") or []
    signed = getattr(obj, "paa_approved_by", None)
    done = 1 if signed is not None and len(configured) > 1 else 0
    steps = [{"order": index, "code": step.get("code"), "label": step.get("label") or step.get("code"),
              "status": "APPROVED" if index <= done else "PENDING",
              "by": _user_name(signed) if index <= done else None, "at": None, "comment": None}
             for index, step in enumerate(configured, start=1)]
    current = steps[done] if done < len(steps) else None
    right = (configured[done] or {}).get("required_right") if current else None
    can = bool(current) and (not right or user.has_perms([str(right)]))
    if can and done and (flow.config or {}).get("enforce_distinct_approvers") and signed is not None and signed.pk == user.pk:
        can = False
    return {"request_id": None, "status": "PENDING", "flow": flow.code, "steps": steps, "current": current,
            "can_decide": can, "why_not": None if can else f"Waiting for someone who may sign the {current['label'] if current else ''} step."}


def cancel_open(user, obj):
    """Close the record's pending request (edited, withdrawn or deleted while under review)."""
    request = open_request(obj)
    if request is None:
        return
    _, ApprovalRequest, ApprovalService = _engine()
    ApprovalRequest.objects.filter(pk=request.pk).update(status="CANCELLED", completed_at=timezone.now())
    step = request.steps.filter(order=request.current_step_order, is_deleted=False).first()
    ApprovalService(user)._close_task(step, failed=True)


def decide(user, obj, decision, comment="", before_final=None):
    """Approve or return the current step. `before_final` runs before the last step is approved, so a record
    that cannot take effect is refused before the engine records the approval."""
    if decision not in ("APPROVED", "RETURNED"):
        raise ValidationError("Choose APPROVED or RETURNED.")
    comment = str(comment or "").strip()
    if decision == "RETURNED" and not comment:
        raise ValidationError("Explain the correction required.")
    request = open_request(obj)
    if request is None and obj.status == IN_REVIEW and not obj.approval_request:
        request = _start_legacy(obj)
    if request is None:
        raise ValidationError(f"This {WHAT[kind_of(obj)]} is not awaiting a decision.")
    step = request.steps.filter(order=request.current_step_order, is_deleted=False).first()
    last = not request.steps.filter(order__gt=step.order, is_deleted=False).exists()
    from approval.models import ApprovalDecision
    signed = {d.step_id: d for d in ApprovalDecision.objects.filter(step__approval_request=request, is_deleted=False)}
    blocked = _blocked(user, request, step, signed)
    # returning for correction is open to whoever may sign the step, even the one who sent it
    if blocked and not (decision == "RETURNED" and blocked in ("requester", "distinct")):
        raise ValidationError(REFUSED[blocked].format(step=step.label or step.code))
    if decision == "APPROVED" and last and before_final:
        before_final()
    _, _, ApprovalService = _engine()
    service = ApprovalService(user)
    result = (service.approve(request.pk, step.pk, comment=comment or None) if decision == "APPROVED"
              else service.return_for_correction(request.pk, step.pk, comment=comment))
    if not result.get("success"):
        raise ValidationError(f"The decision was not recorded: {result.get('message')}")
    if result.get("data", {}).get("status") == "PENDING":
        # a step signed and the next one opened: the record stays in review, but its history shows the signature
        from .workflow_models import PwpWorkflowEvent
        PwpWorkflowEvent.objects.create(created_by=user, object_id=obj.pk, action=f"review_{kind_of(obj)}",
                                        from_status=IN_REVIEW, to_status=IN_REVIEW,
                                        comment=f"{step.label or step.code} approved" + (f": {comment}" if comment else ""))
    return sync(obj.__class__, obj.pk)


def sync(model, pk):
    """Bring a record in line with its approval request. Idempotent: a decision taken here and the engine's signal
    for the same decision apply it once."""
    obj = model.objects.select_for_update(of=("self",)).get(pk=pk)
    if not obj.approval_request:
        return obj
    _, ApprovalRequest, _ = _engine()
    request = ApprovalRequest.objects.filter(pk=obj.approval_request).first()
    if request is None or request.status == "CANCELLED":
        return obj
    target = {"PENDING": IN_REVIEW, "APPROVED": "APPROVED", "RETURNED": "RETURNED", "REJECTED": "RETURNED"}.get(request.status)
    if target is None or obj.status == target:
        return obj
    if obj.status in ("WITHDRAWN", "CANCELLED", "RESOLVED"):  # closed on the Public Works side
        return obj
    previous = obj.status
    if target == "APPROVED" and kind_of(obj) == "completion":
        from .progress import apply_completion
        try:
            apply_completion(obj)
        except ValidationError as error:
            obj.status = "RETURNED"
            obj.save(update_fields=["status", "updated_at"])
            _event(request, obj, previous, " ".join(error.messages))
            return obj
    if target == "APPROVED" and kind_of(obj) == "change":
        from .workflow import apply_participant_change
        try:
            apply_participant_change(obj)
        except ValidationError as error:
            # approved in the inbox but it can no longer take effect: send it back with the reason
            obj.status = "RETURNED"
            obj.save(update_fields=["status", "updated_at"])
            _event(request, obj, previous, " ".join(error.messages))
            return obj
    obj.status = target
    obj.save(update_fields=["status", "updated_at"])
    _event(request, obj, previous, _last_comment(request))
    if kind_of(obj) in ("payroll", "epayment"):
        from .payments import after_review
        after_review(obj)
    if kind_of(obj) == "case":
        from .reconciliation import after_case_review
        after_case_review(obj)
    return obj


def _last_comment(request):
    from approval.models import ApprovalDecision
    decision = ApprovalDecision.objects.filter(step__approval_request=request, is_deleted=False).order_by("-decided_at").first()
    return (decision.comment or "") if decision else ""


def _event(request, obj, previous, comment):
    from approval.models import ApprovalDecision
    from .workflow_models import PwpWorkflowEvent
    decision = ApprovalDecision.objects.filter(step__approval_request=request, is_deleted=False).select_related(
        "approver").order_by("-decided_at").first()
    actor = decision.approver if decision and decision.approver_id else request.requested_by
    PwpWorkflowEvent.objects.create(created_by=actor, object_id=obj.pk, action=f"review_{kind_of(obj)}",
                                    from_status=previous, to_status=obj.status, comment=comment or "")


def review(obj, user):
    """What a page shows about a record's review: every step with who signed it, the current one, and whether this
    user may sign it (or why not)."""
    if not getattr(obj, "approval_request", None):
        return _legacy_review(obj, user) if obj.status == IN_REVIEW else None
    _, ApprovalRequest, _ = _engine()
    request = ApprovalRequest.objects.filter(pk=obj.approval_request).select_related("flow", "requested_by").first()
    if request is None:
        return None
    from approval.models import ApprovalDecision
    from .workflow_schema import _user_name
    decisions = {}
    for decision in ApprovalDecision.objects.filter(step__approval_request=request, is_deleted=False).select_related(
            "approver", "step").order_by("decided_at"):
        decisions[decision.step_id] = decision
    steps, current = [], None
    for step in request.steps.filter(is_deleted=False).order_by("order"):
        decision = decisions.get(step.pk)
        row = {"order": step.order, "code": step.code, "label": step.label or step.code, "status": step.status,
               "by": _user_name(decision.approver) if decision and decision.approver_id else None,
               "at": decision.decided_at.isoformat() if decision and decision.decided_at else None,
               "comment": decision.comment if decision else None}
        steps.append(row)
        if request.status == "PENDING" and step.order == request.current_step_order:
            current = (step, row)
    result = {"request_id": str(request.pk), "status": request.status, "flow": request.flow.code, "steps": steps,
              "current": current[1] if current else None, "can_decide": False, "why_not": None}
    if current:
        result["can_decide"], result["why_not"] = _may_sign(user, request, current[0], decisions)
    return result


WAITING = {
    "right": "Waiting for someone with the right to sign the {step} step.",
    "role": "Waiting for the role assigned to the {step} step.",
    "group": "Waiting for the group assigned to the {step} step.",
    "requester": "You sent this for review, so someone else must sign the {step} step.",
    "distinct": "You already signed an earlier step; a different person must sign the {step} step.",
}
REFUSED = {**WAITING, **{key: "You may not sign the {step} step: it needs another right, role or group."
                         for key in ("right", "role", "group")}}


def _may_sign(user, request, step, decisions):
    """(may sign, why not) for the current step, checked as the engine checks it."""
    reason = _blocked(user, request, step, decisions)
    return reason is None, None if reason is None else WAITING[reason].format(step=step.label or step.code)


def _blocked(user, request, step, decisions):
    from approval.apps import ApprovalConfig
    from approval.services import ApprovalService
    config = request.flow.config or {}
    # as the engine does: the override right passes the right, role and group checks, never the separation of duties
    override = bool(ApprovalConfig.gql_override_perms) and user.has_perms(ApprovalConfig.gql_override_perms)
    if not override:
        if step.required_right and not user.has_perms([step.required_right]):
            return "right"
        if step.assigned_role_id and config.get("enforce_assigned_role") and not ApprovalService._holds_role(user, step.assigned_role_id):
            return "role"
        if step.assigned_group_id and not ApprovalService._in_group(user, step.assigned_group_id):
            return "group"
    if config.get("enforce_requester_not_approver") and request.requested_by_id == user.pk:
        return "requester"
    if config.get("enforce_distinct_approvers") and any(
            decision.approver_id == user.pk and decision.decision == "APPROVED" for decision in decisions.values()):
        return "distinct"
    return None


def pending_counts(user):
    """{kind: number of Public Works records whose current step this user may sign}."""
    _, ApprovalRequest, _ = _engine()
    codes = {code: kind for kind, (code, _, _) in FLOWS.items()}
    counts = {}
    for request in ApprovalRequest.objects.filter(status="PENDING", is_deleted=False, flow__code__in=list(codes)).select_related("flow"):
        step = request.steps.filter(order=request.current_step_order, is_deleted=False).first()
        if step is None:
            continue
        from approval.models import ApprovalDecision
        decisions = {d.step_id: d for d in ApprovalDecision.objects.filter(step__approval_request=request, is_deleted=False)}
        if _may_sign(user, request, step, decisions)[0]:
            kind = codes[request.flow.code]
            counts[kind] = counts.get(kind, 0) + 1
    return counts


def on_engine_decision(**kwargs):
    """Bound to the engine's `finalized` and `return_for_correction` signals: a decision taken in the generic
    Approvals or Tasks inbox updates the Public Works record too."""
    try:
        result = kwargs.get("result") or {}
        data = result.get("data") or {}
        if not data.get("id"):
            return None
        _, ApprovalRequest, _ = _engine()
        request = ApprovalRequest.objects.filter(pk=data["id"]).select_related("flow").first()
        if request is None or not (request.flow.domain or "").startswith(DOMAIN_PREFIX):
            return None
        from django.apps import apps
        model = apps.get_model("public_works_programs", request.flow.domain[len(DOMAIN_PREFIX):])
        if model.objects.filter(pk=request.object_id, approval_request=request.pk).exists():
            sync(model, request.object_id)
    except Exception as error:  # never break the engine's own transaction bookkeeping
        logger.error("public works: syncing an approval decision failed", exc_info=error)
        return [str(error)]
    return None


def seed_flows(apps, schema_editor):
    """Create the Public Works flows with their default steps; a flow an administrator has edited is left alone."""
    try:
        ApprovalFlow = apps.get_model("approval", "ApprovalFlow")
    except LookupError:
        return
    User = apps.get_model("core", "User")
    admin = User.objects.order_by("id").first()
    if admin is None:
        return
    for kind, (code, name, model) in FLOWS.items():
        defaults = FLOW_DEFAULTS.get(kind, {})
        config = {"steps": [dict(step) for step in defaults.get("steps", DEFAULT_STEPS)], "enforce_distinct_approvers": True,
                  **{key: value for key, value in defaults.items() if key != "steps"}}
        flow = ApprovalFlow.objects.filter(code=code).first()
        if flow is None:
            ApprovalFlow.objects.create(id=uuid.uuid4(), code=code, name=name, domain=DOMAIN_PREFIX + model,
                                        is_active=True, config=config, version=1, user_created_id=admin.id,
                                        user_updated_id=admin.id)
        elif not flow.is_user_managed:
            flow.name, flow.domain, flow.config, flow.user_updated_id = name, DOMAIN_PREFIX + model, config, admin.id
            flow.save()
