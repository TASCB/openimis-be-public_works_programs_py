"""Read side of the subproject (SPD) pages: the list, one SPD with its steps, and the programme households it can
take participants from."""
import datetime
from uuid import UUID

import graphene
from django.db.models import Count, Exists, OuterRef, Q
from individual.models import GroupIndividual
from graphene.types.generic import GenericScalar
from individual.models import Group
from location.models import Location

from .apps import PublicWorksProgramsConfig as Config
from . import approvals, spd_attachments, spd_sheet
from .workflow import (OPEN_CHANGE, WORKING_AGE, age_on, busy_elsewhere, household_stand_ins, lineage, location_label,
                       operating_locations, programme_for, require, scoped, spd_households, under, with_disability_flag,
                       years_before)
from .workflow_models import (PwpParticipant, PwpParticipantChange, PwpParticipantList, PwpProgramme, PwpSector, PwpSectorChange, PwpSpd,
                              PwpWorkflowEvent)
from .workflow_schema import _households_with_members, _page, _place, _user_name

STATUSES = ("IN_REVIEW", "APPROVED", "RETURNED")


def _permissions(user):
    return {name: user.has_perms(getattr(Config, key)) for name, key in {
        "capture": "gql_pwp_capture_perms", "paa": "gql_pwp_paa_approve_perms", "tmu": "gql_pwp_tmu_approve_perms",
        "payroll": "gql_pwp_payroll_perms", "settings": "gql_pwp_settings_manage_perms",
        "progress": "gql_pwp_progress_perms", "completion": "gql_pwp_completion_perms",
        "certificate": "gql_pwp_certificate_perms", "spd_search": "gql_pwp_spd_search_perms",
        "spd_capture": "gql_pwp_spd_capture_perms", "spd_update": "gql_pwp_spd_update_perms"}.items()}


# pwpSpds also lists the programmes for the capture, committee and report pages: whoever opens one of those gets
# the programmes, and only the subproject search right adds the subprojects themselves
SPD_LIST_USERS = ("gql_pwp_spd_search_perms", "gql_pwp_spd_capture_perms", "gql_pwp_spd_update_perms",
                  "gql_pwp_cmc_search_perms", "gql_pwp_report_perms")


# one subproject opens for those who browse subprojects, and for those whose work is on its page: editing the data
# sheet, registering its committee, assigning its LSPs, or seeing the committee from the Committees page
SPD_OPENERS = ("gql_pwp_spd_search_perms", "gql_pwp_spd_update_perms", "gql_pwp_cmc_search_perms",
               "gql_pwp_cmc_register_perms", "gql_pwp_lsp_register_perms")


def _step(spd, participant_status, musters):
    """Where the SPD is in its flow: 1 SPD review, 2 participants, 3 list review, 4 attendance."""
    if spd.status != "APPROVED":
        return 1
    if participant_status in (None, PwpParticipantList.DRAFT, PwpParticipantList.RETURNED):
        return 2
    if participant_status != PwpParticipantList.APPROVED:
        return 3
    return 4


def _path(location):
    """The location and its ancestors, region first: [{"id", "name", "type"}, ...]."""
    return [{"id": loc.pk, "name": loc.name, "type": loc.type} for loc in reversed(lineage(location))]


def _spd_row(spd):
    participant_list = getattr(spd, "participant_list", None) if hasattr(spd, "participant_list") else None
    participant_status = participant_list.status if participant_list else None
    musters = getattr(spd, "muster_count", None)
    return {
        "id": str(spd.pk), "name": spd.name, "sector": spd.sector.name, "sector_id": str(spd.sector_id),
        "status": spd.status,
        "programme": {"id": str(spd.programme_id), "code": spd.programme.code, "name": spd.programme.name},
        "location_id": spd.location_id, "location": location_label(spd.location), "place": _place(spd.location),
        "start_date": str(spd.start_date), "end_date": str(spd.end_date), "budget": str(spd.budget),
        "financial_year": spd_sheet.financial_year(spd),
        "participant_status": participant_status,
        "participants": getattr(spd, "participant_count", None),
        "musters": musters, "step": _step(spd, participant_status, musters),
        "implementation_status": spd.implementation_status,
        "completed_on": str(spd.completed_on) if spd.completed_on else None,
        "created_at": spd.created_at.isoformat(),
    }


def _with_counts(spds):
    return spds.select_related("programme", "sector", "location__parent__parent__parent", "participant_list").annotate(
        participant_count=Count("participant_list__participants", distinct=True),
        muster_count=Count("musters", distinct=True))


def _event_row(event, names):
    return {"id": str(event.pk), "object": names.get(event.object_id, ""), "action": event.action,
            "from_status": event.from_status, "to_status": event.to_status, "comment": event.comment,
            "by": _user_name(event.created_by), "at": event.created_at.isoformat()}


def _sector_row(sector):
    return {"id": str(sector.pk), "code": sector.code, "name": sector.name, "description": sector.description,
            "is_active": sector.is_active, "used": sector.used, "data_sheet_fields": sector.data_sheet_fields or [],
            "assets": spd_sheet.sector_assets(sector), "created_at": sector.created_at.isoformat(),
            "updated_at": sector.updated_at.isoformat()}


def _sector_change(change, user):
    proposed = {"code": change.code, "name": change.name, "description": change.description, "is_active": change.is_active,
                "data_sheet_fields": change.data_sheet_fields or [],
                "assets": spd_sheet.sector_assets(change)}
    return {"id": str(change.pk), "sector_id": str(change.sector_id) if change.sector_id else None,
            "kind": "REMOVE" if (change.json_ext or {}).get("remove") else "EDIT" if change.previous else "NEW",
            "proposed": proposed,
            # a change proposed before sectors had assets: the sector had none then
            "previous": {"assets": [], **change.previous} if change.previous else None,
            "note": change.note, "status": change.status, "own": change.created_by_id == user.pk,
            "submitted_by": _user_name(change.created_by), "submitted_at": change.created_at.isoformat(),
            "reviewed_by": _user_name(change.reviewed_by) if change.reviewed_by_id else None,
            "reviewed_at": change.reviewed_at.isoformat() if change.reviewed_at else None,
            "review_comment": change.review_comment}


def _change_row(change, user):
    person = change.participant.individual
    return {
        "id": str(change.pk), "status": change.status, "reason": change.reason,
        "effective_date": str(change.effective_date), "note": change.note,
        "participant": {"id": str(person.pk), "name": f"{person.first_name} {person.last_name}",
                        "household": change.participant.enrollment.household.code},
        "replacement": None if not change.replacement_id else {
            "id": str(change.replacement_id), "name": f"{change.replacement.first_name} {change.replacement.last_name}",
            "household": change.replacement_enrollment.household.code,
            "same_household": change.replacement_enrollment_id == change.participant.enrollment_id},
        "raised_by": _user_name(change.created_by), "raised_at": change.created_at.isoformat(),
        "own": change.created_by_id == user.pk, "review": approvals.review(change, user),
    }


class PwpSubprojectQuery(graphene.ObjectType):
    pwp_spds = GenericScalar(programme_id=graphene.UUID(), search=graphene.String(), status=graphene.String(),
                             sector_id=graphene.UUID(), first=graphene.Int(), offset=graphene.Int(),
                             implementation=graphene.String(),
                             description="SPDs of the user's area, newest first, with their participant and muster counts. "
                                         "`implementation`: NOT_STARTED, IN_PROGRESS, COMPLETION_SUBMITTED, COMPLETED or "
                                         "NOT_COMPLETED.")
    pwp_certificate = GenericScalar(certificate_id=graphene.UUID(required=True),
                                    description="What a subproject completion certificate prints (RPT-11).")

    def resolve_pwp_certificate(self, info, certificate_id):
        from .progress import certificate_print
        from .workflow_models import PwpCertificate
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        certificate = scoped(PwpCertificate.objects.all(), user, "spd__location").get(pk=certificate_id)
        return dict(certificate_print(certificate), id=str(certificate.pk), prints=certificate.prints)
    pwp_spd = GenericScalar(spd_id=graphene.UUID(required=True))
    pwp_spd_candidates = GenericScalar(
        spd_id=graphene.UUID(required=True), search=graphene.String(), first=graphene.Int(), offset=graphene.Int(),
        available=graphene.Boolean(), on_date=graphene.Date(),
        description="The programme's active households at or below the SPD's location, with their members: who can "
                    "work on the SPD start date, who is already on this list and who works on another SPD then. With "
                    "`available`, only households with a member who could still be added (aged 18-65 on `on_date` or "
                    "the start date, no recorded disability, not on this list, not on another SPD then).")
    pwp_participant_stand_ins = GenericScalar(
        spd_id=graphene.UUID(required=True), participant_id=graphene.UUID(required=True), effective_date=graphene.Date(),
        description="Members of a leaving participant's household who could replace them: a replacement comes from the "
                    "same household first, and from another programme household only when there is none.")

    def resolve_pwp_participant_stand_ins(self, info, spd_id, participant_id, effective_date=None):
        user = info.context.user
        require(user, "gql_pwp_capture_perms")
        spd = scoped(PwpSpd.objects.all(), user).get(pk=spd_id)
        participant_list = PwpParticipantList.objects.get(spd=spd)
        participant = participant_list.participants.select_related("enrollment").get(individual_id=participant_id)
        day = effective_date or spd.start_date
        people = household_stand_ins(spd, participant_list, participant.enrollment, day)
        return {"household": participant.enrollment.household.code,
                "members": [{"id": str(person.pk), "first_name": person.first_name, "last_name": person.last_name,
                             "age": age_on(person.dob, day)} for person in people]}

    pwp_spd_locations = GenericScalar(
        programme_id=graphene.UUID(required=True),
        description="Wards and villages inside the programme's approved working PAAs that hold registered programme "
                    "households: where an SPD can be captured.")

    pwp_sectors = GenericScalar(include_inactive=graphene.Boolean(),
                                description="The sectors subprojects are captured under, with how many use each.")

    def resolve_pwp_sectors(self, info, include_inactive=False):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        sectors = PwpSector.objects.annotate(used=Count("spds")).order_by("name")
        if not include_inactive:
            sectors = sectors.filter(is_active=True)
        manage = user.has_perms(Config.gql_pwp_settings_manage_perms)
        review = user.has_perms(Config.gql_pwp_sector_approve_perms)
        result = {"sectors": [_sector_row(sector) for sector in sectors],
                  "permissions": {"manage": manage, "review": review}}
        if include_inactive and (manage or review):
            changes = PwpSectorChange.objects.select_related("created_by", "reviewed_by").order_by("-created_at")
            result["pending"] = [_sector_change(change, user) for change in changes.filter(status=PwpSectorChange.PENDING)]
            result["history"] = [_sector_change(change, user) for change in
                                 changes.exclude(status=PwpSectorChange.PENDING)[:50]]
            pending_ids = {change["sector_id"] for change in result["pending"]}
            for sector in result["sectors"]:
                sector["pending"] = sector["id"] in pending_ids
        return result

    pwp_sector = GenericScalar(sector_id=graphene.UUID(required=True),
                               description="One sector: its details, subproject data sheet and assets, the change "
                                           "awaiting review and earlier changes, and the newest subprojects under it.")

    def resolve_pwp_sector(self, info, sector_id):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        sector = PwpSector.objects.annotate(used=Count("spds")).get(pk=sector_id)
        manage = user.has_perms(Config.gql_pwp_settings_manage_perms)
        review = user.has_perms(Config.gql_pwp_sector_approve_perms)
        result = {"sector": _sector_row(sector), "permissions": {"manage": manage, "review": review},
                  "pending": None, "history": []}
        if manage or review:
            changes = sector.changes.select_related("created_by", "reviewed_by").order_by("-created_at")
            pending = changes.filter(status=PwpSectorChange.PENDING).first()
            result["pending"] = _sector_change(pending, user) if pending else None
            result["history"] = [_sector_change(change, user) for change in
                                 changes.exclude(status=PwpSectorChange.PENDING)[:50]]
        result["sector"]["pending"] = bool(result["pending"])
        # the subprojects under it that this user may see
        spds = scoped(PwpSpd.objects.filter(sector=sector), user) if user.has_perms(Config.gql_pwp_spd_search_perms) \
            else PwpSpd.objects.none()
        result["subprojects"] = [{"id": str(spd.pk), "name": spd.name, "status": spd.status,
                                  "place": location_label(spd.location), "start_date": str(spd.start_date)}
                                 for spd in spds.select_related("location").order_by("-created_at")[:20]]
        result["subprojects_visible"] = spds.count()
        return result

    def resolve_pwp_spds(self, info, programme_id=None, search=None, status=None, sector_id=None, first=None,
                         offset=None, implementation=None):
        user = info.context.user
        require(user, SPD_LIST_USERS)
        first, offset = _page(first, offset)
        spds = scoped(PwpSpd.objects.filter(programme__is_active=True), user)
        if not user.has_perms(Config.gql_pwp_spd_search_perms):
            spds = spds.none()
        if programme_id:
            spds = spds.filter(programme_id=programme_id)
        if search:
            spds = spds.filter(Q(name__icontains=search) | Q(sector__name__icontains=search)
                               | Q(location__name__icontains=search))
        if sector_id:
            spds = spds.filter(sector_id=sector_id)
        if status == "PARTICIPANTS":
            spds = spds.filter(status="APPROVED").exclude(participant_list__status__in=[
                PwpParticipantList.IN_REVIEW, PwpParticipantList.APPROVED])
        elif status == "LIST_REVIEW":
            spds = spds.filter(participant_list__status=PwpParticipantList.IN_REVIEW)
        elif status == "CHANGE_REVIEW":
            spds = spds.filter(participant_list__changes__status="IN_REVIEW").distinct()
        elif status == "PHOTO_OVERDUE":
            from . import progress
            spds = spds.filter(pk__in=progress.photos_overdue(spds))
        elif status == "UPDATE_DUE":
            from . import progress
            spds = spds.filter(pk__in=list(progress.updates_due(spds)))
        elif status == "ATTENDANCE":
            spds = spds.filter(participant_list__status=PwpParticipantList.APPROVED)
        elif status in STATUSES:
            spds = spds.filter(status=status)
        if status in ("NOT_STARTED", "IN_PROGRESS", "COMPLETION_SUBMITTED", "COMPLETED", "NOT_COMPLETED"):
            implementation = status
        if implementation == "COMPLETION_SUBMITTED":
            spds = spds.filter(completion_report__status="IN_REVIEW")
        elif implementation in ("NOT_STARTED", "IN_PROGRESS", "COMPLETED", "NOT_COMPLETED"):
            spds = spds.filter(status="APPROVED", implementation_status=implementation)
        total = spds.count()
        page = _with_counts(spds).order_by("-created_at", "pk")[offset:offset + first]
        programmes = scoped(PwpProgramme.objects.filter(is_active=True), user).order_by("name")
        return {"total_count": total, "spds": [_spd_row(spd) for spd in page],
                "programmes": [{"id": str(p.pk), "code": p.code, "name": p.name,
                                "start_date": str(p.start_date), "end_date": str(p.end_date)} for p in programmes[:200]],
                "permissions": _permissions(user)}

    def resolve_pwp_spd(self, info, spd_id):
        user = info.context.user
        require(user, SPD_OPENERS)
        spd = _with_counts(scoped(PwpSpd.objects.all(), user)).get(pk=spd_id)
        result = _spd_row(spd)
        result.update(description=spd.description, details=spd.details, sheet=spd_sheet.sheet_of(spd),
                      attachments=spd_attachments.listing(spd), capture_source=spd.capture_source,
                      submitted_by=_user_name(spd.created_by),
                      review=approvals.review(spd, user),
                      permissions=_permissions(user), own=spd.created_by_id == user.pk)
        result["programme"].update(paas=[location_label(paa) for paa in operating_locations(spd.programme)],
                                   start_date=str(spd.programme.start_date), end_date=str(spd.programme.end_date))
        participant_list = PwpParticipantList.objects.filter(spd=spd).first()
        open_sheet = spd.status != "APPROVED"
        result["editable"] = result["permissions"]["spd_update"] and open_sheet
        result["deletable"] = (result["permissions"]["spd_capture"] and open_sheet and participant_list is None
                               and not spd.musters.exists())
        households = []
        if participant_list:
            participants = list(participant_list.participants.select_related(
                "individual", "enrollment__household__location__parent__parent__parent").order_by(
                "enrollment__household__code", "individual__last_name", "individual__first_name"))
            pending_participants = set(PwpParticipantChange.objects.filter(
                participant_list=participant_list, status__in=OPEN_CHANGE).values_list("participant_id", flat=True))
            by_household = {}
            for participant in participants:
                household = participant.enrollment.household
                entry = by_household.setdefault(participant.enrollment_id, {
                    "enrollment_id": str(participant.enrollment_id), "code": household.code,
                    "place": _place(household.location), "members": []})
                person = participant.individual
                entry["members"].append({"id": str(person.pk), "first_name": person.first_name,
                                         "last_name": person.last_name, "gender": (person.json_ext or {}).get("gender") or "",
                                         "age": age_on(person.dob, spd.start_date),
                                         "joined_on": str(participant.joined_on) if participant.joined_on else None,
                                         "exited_on": str(participant.exited_on) if participant.exited_on else None,
                                         "exit_reason": participant.exit_reason or None,
                                         "change_pending": participant.pk in pending_participants})
            households = list(by_household.values())
        result["participant_list"] = None if participant_list is None else {
            "id": str(participant_list.pk), "status": participant_list.status, "households": households,
            "review": approvals.review(participant_list, user),
            "own": participant_list.created_by_id == user.pk,
            "changes": [_change_row(change, user) for change in participant_list.changes.select_related(
                "participant__individual", "participant__enrollment__household", "replacement",
                "replacement_enrollment__household", "created_by").order_by("-created_at")[:100]],
        }
        # the programme's months this subproject can have muster rolls for (empty: any month of its dates)
        result["programme_months"] = [{"id": str(month.pk), "number": month.number, "period": f"{month.year}-{month.month:02d}"}
                                      for month in spd.programme.programme_months.filter(is_active=True).order_by("number")
                                      if (month.year, month.month) >= (spd.start_date.year, spd.start_date.month)
                                      and (month.year, month.month) <= (spd.end_date.year, spd.end_date.month)]
        result["has_programme_months"] = spd.programme.programme_months.exists()
        limits = getattr(spd.programme, "working_day_settings", None)
        result["working_day_limit"] = limits.maximum_monthly_days if limits else None
        result["available_households"] = spd_households(spd).filter(
            household__in=Group.get_queryset(None, user)).count()
        result["muster_rolls"] = [{
            "id": str(muster.pk), "year": muster.year, "month": muster.month, "status": muster.status,
            "programme_month": muster.programme_month.number if muster.programme_month_id else None,
            "maximum_days": muster.maximum_days, "daily_wage": str(muster.daily_wage),
            "days_captured": muster.days_captured, "days_completed": muster.days_completed, "present": muster.present,
            "payroll_id": str(muster.payroll_id) if muster.payroll_id else None,
            # its review, for the subproject's Reviews tab (only a roll sent for review has one)
            "review": approvals.review(muster, user),
        } for muster in spd.musters.annotate(
            days_captured=Count("days", distinct=True),
            days_completed=Count("days", filter=Q(days__status="COMPLETED"), distinct=True),
            present=Count("attendance", filter=Q(attendance__present=True), distinct=True),
        ).order_by("-year", "-month")]
        names = {spd.pk: "Subproject"}
        if participant_list:
            names[participant_list.pk] = "Participant list"
        for muster in spd.musters.all():
            names[muster.pk] = f"Muster roll {muster.year}-{muster.month:02d}"
        from .cmc_lsp_schema import staff_for_spd, _permissions as staff_permissions
        staff = staff_for_spd(spd)
        rights = staff_permissions(user)
        # the committee and the LSPs are shown only to those who may see or register them
        result.update(cmc=staff["cmc"] if rights["cmc_search"] or rights["cmc_register"] else None,
                      lsps=staff["lsps"] if rights["lsp_search"] or rights["lsp_register"] else [])
        result["permissions"].update({f"staff_{key}": value for key, value in rights.items()})
        result["cmc_review"] = None
        if staff["cmc"]:
            names[UUID(staff["cmc"]["id"])] = "Committee"
            from .workflow_models import PwpCmc
            result["cmc_review"] = approvals.review(PwpCmc.objects.get(pk=staff["cmc"]["id"]), user)
        from .progress import spd_progress
        result["progress"] = spd_progress(spd, user)
        result["implementation_status"] = result["progress"]["implementation_status"]
        result["sector_fields"] = spd.sector.data_sheet_fields or []
        if result["progress"]["completion"]:
            names[UUID(result["progress"]["completion"]["id"])] = "Completion report"
        for photo in spd.photos.all():
            names[photo.pk] = f"{photo.kind.title()} photo"
        for row in spd.progress_updates.all():
            names[row.pk] = f"Progress {row.year}-{row.month:02d}"
        for certificate in spd.certificates.all():
            names[certificate.pk] = f"Certificate {certificate.number}"
        result["events"] = [_event_row(event, names) for event in PwpWorkflowEvent.objects.filter(
            object_id__in=list(names)).select_related("created_by").order_by("-created_at")[:200]]
        return result

    def resolve_pwp_spd_candidates(self, info, spd_id, search=None, first=None, offset=None, available=False,
                                   on_date=None):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        first, offset = _page(first, offset)
        spd = scoped(PwpSpd.objects.select_related("programme"), user).get(pk=spd_id)
        enrollments = spd_households(spd).filter(household__in=Group.get_queryset(None, user))
        if search:
            enrollments = enrollments.filter(
                Q(household__code__icontains=search)
                | Q(household__groupindividuals__individual__first_name__icontains=search, household__groupindividuals__is_deleted=False)
                | Q(household__groupindividuals__individual__last_name__icontains=search, household__groupindividuals__is_deleted=False)
            ).distinct()
        day = on_date or spd.start_date
        if available:
            taken = PwpParticipant.objects.filter(
                Q(participant_list__spd=spd) | Q(participant_list__spd__programme_id=spd.programme_id,
                                                participant_list__spd__start_date__lte=spd.end_date,
                                                participant_list__spd__end_date__gte=spd.start_date,
                                                exited_on__isnull=True)).values("individual_id")
            free = with_disability_flag(GroupIndividual.objects.filter(
                group_id=OuterRef("household_id"), is_deleted=False, individual__is_deleted=False,
                individual__dob__gt=years_before(day, WORKING_AGE[1] + 1), individual__dob__lte=years_before(day, WORKING_AGE[0]),
            ).exclude(individual_id__in=taken), "individual__").filter(disabled=False)
            enrollments = enrollments.filter(Exists(free))
        total = enrollments.count()
        page = list(enrollments.select_related("household__location__parent__parent__parent")
                    .order_by("household__code", "pk")[offset:offset + first])
        rows = _households_with_members([enrollment.household for enrollment in page])
        member_ids = [member["id"] for row in rows for member in row["members"]]
        busy = {str(pk): name for pk, name in busy_elsewhere(spd, member_ids).items()}
        listed = {str(pk) for pk in PwpParticipant.objects.filter(participant_list__spd=spd).values_list(
            "individual_id", flat=True)}
        for row, enrollment in zip(rows, page):
            row["enrollment_id"] = str(enrollment.pk)
            for member in row["members"]:
                dob = datetime.date.fromisoformat(member["dob"]) if member["dob"] else None
                member["age"] = age_on(dob, day)
                member["able"] = (member["age"] is not None and WORKING_AGE[0] <= member["age"] <= WORKING_AGE[1]
                                  and not member["disabled"])
                member["busy"] = busy.get(member["id"])
                member["listed"] = member["id"] in listed
        return {"total_count": total, "households": rows}

    def resolve_pwp_spd_locations(self, info, programme_id):
        user = info.context.user
        require(user, ("gql_pwp_spd_capture_perms", "gql_pwp_spd_update_perms"))
        programme = programme_for(user, programme_id)
        paas = [paa.pk for paa in operating_locations(programme)]
        if not paas:
            return {"locations": [], "paas": [], "financial_years": []}
        held = set(programme.households.filter(
            household__is_deleted=False, beneficiary__status="ACTIVE").values_list("household__location_id", flat=True))
        villages = scoped(Location.objects.filter(validity_to__isnull=True, pk__in=held), user, "pk").filter(
            under(paas, "parent") | Q(pk__in=paas)).select_related("parent__parent__parent")
        counts = dict(programme.households.filter(household__is_deleted=False, beneficiary__status="ACTIVE").values(
            "household__location_id").annotate(n=Count("pk")).values_list("household__location_id", "n"))
        locations = {}
        for village in villages:
            locations[village.pk] = {"id": village.pk, "type": village.type, "label": location_label(village),
                                     "path": _path(village), "households": counts.get(village.pk, 0)}
            ward = village.parent
            if ward is not None and ward.type == "W":
                entry = locations.setdefault(ward.pk, {"id": ward.pk, "type": "W", "label": location_label(ward),
                                                       "path": _path(ward), "households": 0})
                entry["households"] += counts.get(village.pk, 0)
        return {"locations": sorted(locations.values(), key=lambda loc: loc["label"]),
                "paas": [location_label(paa) for paa in operating_locations(programme)],
                "financial_years": spd_sheet.financial_years(programme.start_date, programme.end_date)}
