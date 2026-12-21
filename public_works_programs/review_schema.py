"""Awaiting review: every Public Works record in review in the user's area, across the nine review flows (see
approvals.FLOWS), with what this user may sign now (`MINE`) or everything in review (`ALL`, to see where work waits)."""
import graphene
from django.apps import apps
from django.db.models import Q
from graphene.types.generic import GenericScalar

from . import approvals
from .apps import PublicWorksProgramsConfig as Config
from .workflow import require, scoped, within_user_area
from .workflow_models import PwpProgramme
from .workflow_schema import _page, _user_name

# who may open the page: whoever holds a Public Works review right (the default signers of the flows' steps)
REVIEW_RIGHTS = ("gql_pwp_paa_approve_perms", "gql_pwp_tmu_approve_perms", "gql_pwp_epayment_approve_perms")
# records under a subproject: the path to its location, which the user's area is checked against
SPD_LOCATION = {"spd": "location", "list": "spd__location", "muster": "spd__location", "cmc": "spd__location",
                "change": "participant_list__spd__location", "completion": "spd__location"}
RELATED = {"spd": ("location",), "list": ("spd__location",), "muster": ("spd__location",), "cmc": ("spd__location",),
           "change": ("participant_list__spd__location", "participant__individual"),
           "completion": ("spd__location",), "payroll": ("batch__programme", "paa"),
           "epayment": ("batch__programme", "paa"), "case": ("batch__programme", "paa", "benefit")}
KINDS = [("spd", "Subprojects"), ("list", "Participant lists"), ("change", "Participant exits and replacements"),
         ("cmc", "Committees (CMC)"), ("muster", "Muster rolls"), ("completion", "Completion reports"),
         ("payroll", "PAA payroll reviews"), ("epayment", "Electronic payment lists"),
         ("case", "Unpaid and underpaid payments")]


def _records(user, kind, request_ids):
    """This kind's records in the user's area whose open request is one of `request_ids`, and those in review with
    no request yet (sent before reviews ran on the engine: deciding one opens its request)."""
    model = apps.get_model("public_works_programs", approvals.FLOWS[kind][2])
    query = model.objects.filter(Q(approval_request__in=request_ids) | Q(
        approval_request__isnull=True, status=approvals.IN_REVIEW)).select_related(*RELATED[kind])
    if kind in SPD_LOCATION:
        return list(scoped(query, user, SPD_LOCATION[kind]))
    # payments: the programmes the user sees; TMU (the payroll right) every PAA, others the PAAs in their area
    query = query.filter(batch__programme__in=scoped(PwpProgramme.objects.all(), user))
    every_paa = user.has_perms(Config.gql_pwp_payroll_perms)
    return [record for record in query if every_paa or record.paa_id is None or within_user_area(user, [record.paa])]


def _item(kind, record):
    """Where the record is, what deciding it sends (an executePwp action) and which page opens it."""
    summary = approvals._summary(record)
    item = {"kind": kind, "what": summary["what"], "name": summary["name"], "subproject": summary.get("subproject"),
            "place": "", "amount": None, "id": str(record.pk)}
    if kind in SPD_LOCATION:
        spd = record.participant_list.spd if kind == "change" else record if kind == "spd" else record.spd
        item.update(place=spd.location.name if spd.location_id else "",
                    open={"page": "muster", "id": str(record.pk)} if kind == "muster"
                    else {"page": "subproject", "id": str(spd.pk), "tab": "reviews"})
        item["action"], item["data"] = {
            "spd": ("review_spd", {"id": str(record.pk)}), "list": ("review_participants", {"spd_id": str(spd.pk)}),
            "change": ("review_participant_change", {"id": str(record.pk)}), "cmc": ("review_cmc", {"id": str(record.pk)}),
            "muster": ("review_muster", {"id": str(record.pk)}), "completion": ("review_completion", {"id": str(record.pk)}),
        }[kind]
        return item
    item.update(place=record.paa.name if record.paa_id else "",
                open={"page": "payroll", "id": str(record.batch_id),
                      "tab": {"payroll": "shares", "epayment": "lists", "case": "reconciliation"}[kind]})
    if kind == "payroll":
        item.update(amount=str(record.amount), action="review_payroll_share", data={"id": str(record.pk)})
    elif kind == "epayment":
        item.update(amount=str(record.with_account_amount), action="review_epayment_list", data={"id": str(record.pk)})
    else:
        item.update(amount=str(record.shortfall), action="review_payment_case", data={"case_id": str(record.pk)})
    return item


def awaiting(user):
    """Every record in review in the user's area, newest request first, each with its review (steps, the current
    one, and whether this user may sign it)."""
    _, ApprovalRequest, _ = approvals._engine()
    codes = {code: kind for kind, (code, _, _) in approvals.FLOWS.items()}
    requests = list(ApprovalRequest.objects.filter(status="PENDING", is_deleted=False, flow__code__in=list(codes))
                    .select_related("flow", "requested_by").order_by("-requested_at"))
    by_kind = {kind: [] for kind in approvals.FLOWS}
    for request in requests:
        by_kind[codes[request.flow.code]].append(request.pk)
    by_id = {request.pk: request for request in requests}
    items = []
    for kind, ids in by_kind.items():
        for record in _records(user, kind, ids):
            request = by_id.get(record.approval_request)
            when = request.requested_at if request and request.requested_at else record.updated_at
            item = _item(kind, record)
            item.update(request_id=str(request.pk) if request else None,
                        requested_by=_user_name(request.requested_by if request else record.created_by),
                        requested_at=when.isoformat() if when else None, review=approvals.review(record, user))
            items.append(item)
    return sorted(items, key=lambda item: item["requested_at"] or "", reverse=True)


class PwpReviewQuery(graphene.ObjectType):
    pwp_awaiting_review = GenericScalar(
        scope=graphene.String(), kind=graphene.String(), search=graphene.String(), first=graphene.Int(),
        offset=graphene.Int(),
        description="Public Works records in review in the user's area: MINE (default) those whose current step this "
                    "user may sign, ALL every one; by kind and search, newest first. `counts` has MINE and ALL, "
                    "`kinds` the number of each kind in the scope.")

    def resolve_pwp_awaiting_review(self, info, scope=None, kind=None, search=None, first=None, offset=None):
        user = info.context.user
        require(user, REVIEW_RIGHTS)
        first, offset = _page(first, offset)
        items = awaiting(user)
        mine = [item for item in items if item["review"] and item["review"]["can_decide"]]
        shown = items if (scope or "MINE").upper() == "ALL" else mine
        if search:
            needle = search.strip().lower()
            shown = [item for item in shown if any(needle in (item.get(key) or "").lower()
                                                   for key in ("name", "subproject", "place", "requested_by"))]
        kinds = {}
        for item in shown:
            kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
        if kind:
            shown = [item for item in shown if item["kind"] == kind]
        return {"total_count": len(shown), "counts": {"MINE": len(mine), "ALL": len(items)}, "kinds": kinds,
                "kind_labels": [[key, label] for key, label in KINDS],
                "items": shown[offset:offset + first]}
