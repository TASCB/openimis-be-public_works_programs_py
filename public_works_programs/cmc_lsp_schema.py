"""Read side of CMCs and LSPs (SRS FR 3.1.5, 3.1.9, 3.1.11, RPT-01): a subproject's committee, the lists of
committees and LSPs, one LSP with its assignments, and a programme's CMC / LSP daily rates."""
import graphene
from django.db.models import Count, Q
from graphene.types.generic import GenericScalar

from .apps import PublicWorksProgramsConfig as Config
from . import approvals
from .cmc_lsp import listed_staff, lsp_of, programme_rates
from .workflow import location_label, programme_for, require, scoped
from .workflow_models import PwpCmc, PwpCmcMember, PwpLsp, PwpLspAssignment, PwpSpd, PwpStaffAttendance, PwpWorkflowEvent
from .workflow_schema import _page, _place, _user_name


def person_row(person):
    ext = person.json_ext or {}
    return {"id": str(person.pk), "first_name": person.first_name, "last_name": person.last_name,
            "name": f"{person.first_name} {person.last_name}", "dob": str(person.dob) if person.dob else None,
            "gender": ext.get("gender") or ""}


def member_row(member):
    return dict(person_row(member.individual), member_id=str(member.pk), position=member.position,
                phone=member.phone, is_active=member.is_active)


def cmc_row(cmc, user=None, members=True):
    result = {"id": str(cmc.pk), "name": cmc.name, "status": cmc.status,
              "formed_on": str(cmc.formed_on) if cmc.formed_on else None,
              "spd": {"id": str(cmc.spd_id), "name": cmc.spd.name, "place": _place(cmc.spd.location),
                      "status": cmc.spd.status, "start_date": str(cmc.spd.start_date), "end_date": str(cmc.spd.end_date)}}
    if members:
        active = [member_row(member) for member in cmc.members.select_related("individual").order_by(
            "-is_active", "position", "individual__last_name") if member.is_active]
        result["members"] = active
        result["member_count"] = len(active)
    if user is not None:
        result["review"] = approvals.review(cmc, user)
    return result


def lsp_row(lsp, assignments=False):
    result = dict(person_row(lsp.individual), id=str(lsp.pk), individual_id=str(lsp.individual_id),
                  nin=lsp.nin, phone=lsp.phone, skill=lsp.skill, is_active=lsp.is_active,
                  paa={"id": lsp.location_id, "name": lsp.location.name, "label": location_label(lsp.location)},
                  user={"id": str(lsp.user_id), "name": _user_name(lsp.user)} if lsp.user_id else None)
    if assignments:
        result["assignments"] = [assignment_row(a) for a in lsp.assignments.select_related(
            "spd__location__parent__parent__parent").order_by("-start_date")]
    return result


def assignment_row(assignment):
    return {"id": str(assignment.pk), "spd": {"id": str(assignment.spd_id), "name": assignment.spd.name,
                                             "place": _place(assignment.spd.location)},
            "start_date": str(assignment.start_date),
            "end_date": str(assignment.end_date) if assignment.end_date else None}


def staff_for_spd(spd):
    """The committee and LSPs shown beside a subproject's households (FR 3.1.5)."""
    cmc = PwpCmc.objects.filter(spd=spd).select_related("spd__location").first()
    lsps = PwpLspAssignment.objects.filter(spd=spd, lsp__is_active=True).select_related(
        "lsp__individual", "lsp__location", "lsp__user", "spd__location")
    return {"cmc": cmc_row(cmc) if cmc else None,
            "lsps": [dict(lsp_row(a.lsp), assignment=assignment_row(a)) for a in lsps]}


def muster_staff(muster):
    """CMC members and LSPs on a muster roll: who is expected and their attendance per day (FR 3.1.11)."""
    records = list(muster.staff_attendance.order_by("work_date"))
    expected = {}
    for day in [d.work_date for d in muster.days.all()] or [max(muster.spd.start_date, _first(muster))]:
        for individual_id, (kind, member, lsp) in listed_staff(muster.spd, day).items():
            person = (member or lsp).individual
            expected[individual_id] = dict(person_row(person), kind=kind,
                                           position=member.position if member else None,
                                           lsp_id=str(lsp.pk) if lsp else None)
    for record in records:
        if record.individual_id not in expected:
            expected[record.individual_id] = dict(person_row(record.individual), kind=record.kind, position=None,
                                                  lsp_id=str(record.lsp_id) if record.lsp_id else None)
    present = {}
    for record in records:
        if record.present:
            present[(record.kind)] = present.get(record.kind, 0) + 1
    cmc_rate, lsp_rate = muster.cmc_daily_wage, muster.lsp_daily_wage
    return {
        "people": sorted(expected.values(), key=lambda row: (row["kind"], row["last_name"], row["first_name"])),
        "attendance": [{"date": str(r.work_date), "individual_id": str(r.individual_id), "kind": r.kind,
                        "present": r.present, "remarks": r.remarks} for r in records],
        "cmc_daily_wage": str(cmc_rate) if cmc_rate is not None else None,
        "lsp_daily_wage": str(lsp_rate) if lsp_rate is not None else None,
        "totals": {kind: {"present_days": present.get(kind, 0),
                          "amount": str(present.get(kind, 0) * rate) if rate is not None else None}
                   for kind, rate in (("CMC", cmc_rate), ("LSP", lsp_rate))},
    }


def _first(muster):
    import datetime
    return datetime.date(muster.year, muster.month, 1)


class PwpCmcLspQuery(graphene.ObjectType):
    pwp_cmc = GenericScalar(spd_id=graphene.UUID(), cmc_id=graphene.UUID(),
                            description="A subproject's community management committee with its members and review.")
    pwp_cmcs = GenericScalar(programme_id=graphene.UUID(), location_id=graphene.Int(), status=graphene.String(),
                             search=graphene.String(), first=graphene.Int(), offset=graphene.Int(),
                             description="Committees, filterable by programme, location (region to village) and status.")
    pwp_lsps = GenericScalar(location_id=graphene.Int(), spd_id=graphene.UUID(), search=graphene.String(),
                             include_inactive=graphene.Boolean(), first=graphene.Int(), offset=graphene.Int(),
                             description="Local service providers, filterable by location and subproject.")
    pwp_lsp = GenericScalar(lsp_id=graphene.UUID(required=True),
                            description="One LSP with their subproject assignments and history.")
    pwp_staff_rates = GenericScalar(programme_id=graphene.UUID(required=True),
                                    description="A programme's dated CMC and LSP daily rates.")
    pwp_my_lsp = GenericScalar(description="The LSP linked to the signed-in user and the subprojects they serve.")

    def resolve_pwp_cmc(self, info, spd_id=None, cmc_id=None):
        user = info.context.user
        require(user, ("gql_pwp_cmc_search_perms", "gql_pwp_cmc_register_perms"))
        query = scoped(PwpCmc.objects.select_related("spd__location__parent__parent__parent"), user, "spd__location")
        cmc = query.filter(pk=cmc_id).first() if cmc_id else query.filter(spd_id=spd_id).first()
        if cmc is None:
            spd = scoped(PwpSpd.objects.all(), user).get(pk=spd_id)
            return {"cmc": None, "spd": {"id": str(spd.pk), "name": spd.name, "status": spd.status},
                    "permissions": _permissions(user)}
        events = PwpWorkflowEvent.objects.filter(object_id=cmc.pk).select_related("created_by").order_by("-created_at")
        return {"cmc": cmc_row(cmc, user), "permissions": _permissions(user),
                "events": [{"action": e.action, "from_status": e.from_status, "to_status": e.to_status,
                            "comment": e.comment, "by": _user_name(e.created_by), "at": e.created_at.isoformat()}
                           for e in events[:100]]}

    def resolve_pwp_cmcs(self, info, programme_id=None, location_id=None, status=None, search=None, first=None,
                         offset=None):
        """The Committees page: every committee in the user's area with what it is waiting for, or, with status
        NONE, the approved subprojects that have no committee yet. `counts` has the number in each status."""
        user = info.context.user
        require(user, "gql_pwp_cmc_search_perms")
        first, offset = _page(first, offset)
        spds = scoped(PwpSpd.objects.filter(programme__is_active=True), user)
        if programme_id:
            spds = spds.filter(programme_id=programme_id)
        if location_id:
            spds = spds.filter(_under(location_id, "location"))
        cmcs = PwpCmc.objects.filter(spd__in=spds)
        without = spds.filter(status="APPROVED").exclude(pk__in=PwpCmc.objects.values("spd_id"))
        if search:
            cmcs = cmcs.filter(Q(name__icontains=search) | Q(spd__name__icontains=search))
            without = without.filter(name__icontains=search)
        counts = dict(cmcs.values("status").annotate(n=Count("pk")).values_list("status", "n"))
        counts["NONE"] = without.count()
        if status == "NONE":
            total = counts["NONE"]
            page = without.select_related("programme", "location__parent__parent__parent").order_by("name", "pk")[
                offset:offset + first]
            rows = [{"id": None, "name": None, "status": "NONE", "formed_on": None, "member_count": 0, "review": None,
                     "programme": {"id": str(spd.programme_id), "code": spd.programme.code},
                     "spd": {"id": str(spd.pk), "name": spd.name, "place": _place(spd.location), "status": spd.status,
                             "start_date": str(spd.start_date), "end_date": str(spd.end_date)}} for spd in page]
        else:
            if status:
                cmcs = cmcs.filter(status=status)
            total = cmcs.count()
            page = cmcs.select_related("spd__programme", "spd__location__parent__parent__parent").order_by(
                "spd__name", "pk")[offset:offset + first]
            rows = []
            for cmc in page:
                row_ = cmc_row(cmc, user if cmc.status == PwpCmc.IN_REVIEW else None)
                row_["programme"] = {"id": str(cmc.spd.programme_id), "code": cmc.spd.programme.code}
                row_.pop("members", None)
                rows.append(row_)
        return {"total_count": total, "cmcs": rows, "counts": counts, "permissions": _permissions(user)}

    def resolve_pwp_lsps(self, info, location_id=None, spd_id=None, search=None, include_inactive=False, first=None,
                         offset=None):
        user = info.context.user
        # registering an LSP or assigning one to a subproject searches the existing LSPs first
        require(user, ("gql_pwp_lsp_search_perms", "gql_pwp_lsp_register_perms"))
        first, offset = _page(first, offset)
        lsps = scoped(PwpLsp.objects.all(), user)
        if not include_inactive:
            lsps = lsps.filter(is_active=True)
        if location_id:
            lsps = lsps.filter(_under(location_id, "location") | Q(assignments__spd__location_id=location_id)).distinct()
        if spd_id:
            lsps = lsps.filter(assignments__spd_id=spd_id).distinct()
        if search:
            lsps = lsps.filter(Q(individual__first_name__icontains=search) | Q(individual__last_name__icontains=search)
                               | Q(phone__icontains=search) | Q(nin__icontains=search))
        total = lsps.count()
        page = lsps.select_related("individual", "location", "user").annotate(
            assignment_count=Count("assignments", distinct=True)).order_by(
            "individual__last_name", "individual__first_name", "pk")[offset:offset + first]
        return {"total_count": total, "permissions": _permissions(user),
                "lsps": [dict(lsp_row(lsp), assignments=lsp.assignment_count) for lsp in page]}

    def resolve_pwp_lsp(self, info, lsp_id):
        user = info.context.user
        require(user, ("gql_pwp_lsp_search_perms", "gql_pwp_lsp_register_perms"))
        lsp = scoped(PwpLsp.objects.select_related("individual", "location", "user"), user).get(pk=lsp_id)
        return {"lsp": lsp_row(lsp, assignments=True), "permissions": _permissions(user)}

    def resolve_pwp_staff_rates(self, info, programme_id):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        programme = programme_for(user, programme_id)
        return {"programme_id": str(programme.pk), "rates": programme_rates(programme.pk)}

    def resolve_pwp_my_lsp(self, info):
        user = info.context.user
        lsp = lsp_of(user)
        if lsp is None:
            return {"lsp": None}
        return {"lsp": lsp_row(lsp, assignments=True)}


def _under(location_id, prefix):
    return (Q(**{f"{prefix}_id": location_id}) | Q(**{f"{prefix}__parent_id": location_id})
            | Q(**{f"{prefix}__parent__parent_id": location_id}) | Q(**{f"{prefix}__parent__parent__parent_id": location_id}))


def _permissions(user):
    return {name: user.has_perms(getattr(Config, key)) for name, key in {
        "cmc_search": "gql_pwp_cmc_search_perms", "cmc_register": "gql_pwp_cmc_register_perms",
        "lsp_search": "gql_pwp_lsp_search_perms", "lsp_register": "gql_pwp_lsp_register_perms",
        "capture": "gql_pwp_capture_perms",
        "lsp_capture": "gql_pwp_lsp_capture_perms", "settings": "gql_pwp_settings_manage_perms"}.items()}


__all__ = ["PwpCmcLspQuery", "staff_for_spd", "muster_staff", "PwpCmcMember", "PwpStaffAttendance"]
