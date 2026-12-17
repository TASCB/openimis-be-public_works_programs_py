"""A shared, permission-checked API for the PWP web workspace and mobile capture."""
import graphene
from graphene.types.generic import GenericScalar
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError
from uuid import UUID
from django.db.models import Case, Count, F, FloatField, Prefetch, Q, When
from django.db.models.functions import Cast
from django.db.models.fields.json import KeyTextTransform
from individual.models import Group, GroupIndividual
from location.models import Location
from .apps import PublicWorksProgramsConfig as Config
from .workflow import (LINEAGE, LOCATION_TYPES, MAX_REGISTERED_HOUSEHOLDS, WORKING_AGE, RegistrationArea, age_on,
                       assigned_locations, execute, household_cutoff, location_label, pmt_eligible, programme_for,
                       registration_paas, require, scoped, today, under, with_disability_flag, with_eligible_member,
                       SELF_TARGETING_BELOW, enrolled_by_village, locations_under, low_coverage_villages, pct_enrolled)
from .workflow_models import (PwpProgramme, PwpWageSettings, PwpWorkingDaySettings, PwpHousehold, PwpSpd, PwpMuster,
                              PwpWorkflowEvent, PwpLocationChange, PwpParticipant)


def row(obj, fields):
    result = {"id": str(obj.pk)}
    for field in fields.split():
        value = getattr(obj, field)
        result[field] = value if isinstance(value, (bool, int, dict, list)) or value is None else str(value)
    return result


class PwpWorkflowQuery(graphene.ObjectType):
    pwp_settings = GenericScalar(programme_id=graphene.UUID())

    def resolve_pwp_settings(self, info, programme_id=None):
        user = info.context.user
        require(user, "gql_pwp_settings_manage_perms")
        result = {
            "permissions": {"settings": True},
            "programmes": [row(p, "code name") for p in scoped(PwpProgramme.objects.filter(is_active=True), user).order_by("name")[:200]],
            "programme_id": None, "wage_settings": None, "working_day_settings": None,
        }
        if programme_id:
            programme = programme_for(user, programme_id)
            result["programme_id"] = str(programme.pk)
            wage = PwpWageSettings.objects.filter(programme=programme).first()
            limits = PwpWorkingDaySettings.objects.filter(programme=programme).first()
            result["wage_settings"] = row(wage, "daily_wage updated_at") if wage else None
            result["working_day_settings"] = row(limits, "maximum_monthly_days maximum_total_days updated_at") if limits else None
        return result

    pwp_workspace = GenericScalar(programme_id=graphene.UUID(), spd_id=graphene.UUID(),
        muster_id=graphene.UUID(), search=graphene.String(), offset=graphene.Int(), benefit_plan_id=graphene.UUID())

    def resolve_pwp_workspace(self, info, programme_id=None, spd_id=None, muster_id=None, search="", offset=0, benefit_plan_id=None):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        result = {"permissions": {name: user.has_perms(getattr(Config, key)) for name, key in {
            "manage": "gql_pwp_programme_manage_perms", "capture": "gql_pwp_capture_perms",
            "paa": "gql_pwp_paa_approve_perms", "tmu": "gql_pwp_tmu_approve_perms",
            "settings": "gql_pwp_settings_manage_perms",
            "payroll": "gql_pwp_payroll_perms"}.items()}}
        from social_protection.models import BenefitPlan
        result["benefit_plans"] = [row(plan, "name code") for plan in BenefitPlan.objects.filter(is_deleted=False, type="GROUP").order_by("name")[:500]] if result["permissions"]["manage"] else []
        programmes = scoped(PwpProgramme.objects.all(), user)
        if result["permissions"]["manage"]:
            programmes |= PwpProgramme.objects.filter(is_active=False, location__isnull=True, pmt_cutoff__isnull=True)
        if benefit_plan_id:
            programmes = programmes.filter(benefit_plan_id=benefit_plan_id, benefit_plan__is_deleted=False)
        result["programmes"] = [row(p, "code name benefit_plan_id location_id pmt_cutoff start_date end_date is_active")
            for p in programmes.order_by("name")[:200]]
        result["locations"] = [dict(row(loc, "name code type parent_id"), label=f"{loc.name} ({loc.code})")
            for loc in scoped(Location.objects.filter(validity_to__isnull=True, type__in=["R", "D"]), user, "pk").order_by("name")[:2000]]
        result["programme_locations"] = result["locations"]
        if benefit_plan_id and not programme_id:
            programme_id = result["programmes"][0]["id"] if result["programmes"] else None
        if not programme_id:
            return result
        if benefit_plan_id and not programmes.filter(pk=programme_id).exists():
            raise PermissionDenied("This programme is unavailable in the selected benefit plan.")
        result["programme_id"] = str(programme_id)
        if result["permissions"]["manage"] and PwpProgramme.objects.filter(
            pk=programme_id, is_active=False, location__isnull=True, pmt_cutoff__isnull=True,
        ).exists():
            return result
        programme = programme_for(user, programme_id)
        wage = PwpWageSettings.objects.filter(programme=programme).first()
        limits = PwpWorkingDaySettings.objects.filter(programme=programme).first()
        result["wage_settings"] = row(wage, "daily_wage updated_at") if wage else None
        result["working_day_settings"] = row(limits, "maximum_monthly_days maximum_total_days updated_at") if limits else None
        if result["permissions"]["payroll"] and not benefit_plan_id:
            from contribution_plan.models import PaymentPlan
            from payment_cycle.models import PaymentCycle
            from payroll.models import PaymentPoint
            from payroll.payments_registry import PaymentMethodStorage
            from django.contrib.contenttypes.models import ContentType
            result["payment_plans"] = [row(p, "name code") for p in PaymentPlan.objects.filter(is_deleted=False,
                benefit_plan_id=str(programme.benefit_plan_id), benefit_plan_type=ContentType.objects.get_for_model(BenefitPlan))]
            result["payment_cycles"] = [row(c, "code start_date end_date") for c in PaymentCycle.objects.filter(is_deleted=False, status="ACTIVE").order_by("-start_date")[:100]]
            result["payment_methods"] = [m["name"] for m in PaymentMethodStorage.get_all_available_payment_methods()]
            result["payment_points"] = [row(p, "name") for p in scoped(PaymentPoint.objects.filter(is_deleted=False), user)[:500]]
        enrollments = PwpHousehold.objects.filter(programme=programme, beneficiary__is_deleted=False, beneficiary__status="ACTIVE", household__in=Group.get_queryset(None, user), household__is_deleted=False).select_related("household").prefetch_related(Prefetch("household__groupindividuals", queryset=GroupIndividual.objects.filter(is_deleted=False, individual__is_deleted=False).select_related("individual"), to_attr="pwp_members"))
        result["enrollments"] = [dict(row(e, "household_id pmt_score cutoff_used"), code=e.household.code,
            location_id=e.household.location_id, workers=[dict(row(m.individual, "first_name last_name dob"), role=m.role)
                for m in e.household.pwp_members])
            for e in enrollments.order_by("household__code")[:500]]
        result["locations"] = [dict(row(loc, "name code type parent_id"), label=f"{loc.name} ({loc.code})")
            for loc in scoped(Location.objects.filter(validity_to__isnull=True, pk__in=enrollments.values("household__location_id")), user, "pk").order_by("name")]
        registered = programme.households.all()
        remaining = max(0, MAX_REGISTERED_HOUSEHOLDS - registered.count())
        result["registration_limit"] = MAX_REGISTERED_HOUSEHOLDS
        result["registration_remaining"] = remaining
        result["registration_districts"] = [row(district, "name code")
            for district in programme.registration_districts.order_by("name")]
        result["eligible_households"] = []
        result["next_offset"] = None
        area = RegistrationArea(user, programme)
        result["registration_area"] = area.as_dict()
        if remaining and result["permissions"]["capture"] and not area.reason:
            offset = max(0, offset or 0)
            candidates = area.households(Group.objects.filter(is_deleted=False)).exclude(
                pk__in=registered.values("household_id")).exclude(pk__in=pct_enrolled())
            candidates = with_eligible_member(candidates)
            if search:
                candidates = candidates.filter(code__icontains=search)
            candidates = list(candidates.order_by("code", "pk")[offset:offset + 501])
            for group in candidates[:500]:
                try:
                    score = (group.json_ext or {}).get("pmt_score_household")
                    cutoff = household_cutoff(programme, group)
                    if cutoff is not None and pmt_eligible(score, cutoff):
                        result["eligible_households"].append(dict(row(group, "code location_id"), pmt_score=str(score)))
                except ValidationError:
                    continue
            result["next_offset"] = offset + 500 if len(candidates) > 500 else None
        if benefit_plan_id:
            return result
        spds = scoped(PwpSpd.objects.filter(programme=programme), user).order_by("-created_at")
        result["spds"] = [row(s, "name sector description location_id start_date end_date budget capture_source status details") for s in spds[:500]]
        if spd_id:
            spd = spds.get(pk=spd_id)
            result["musters"] = [row(m, "year month maximum_days maximum_monthly_days maximum_total_days daily_wage status payroll_id") for m in spd.musters.order_by("-year", "-month")]
        if muster_id:
            muster = scoped(PwpMuster.objects.filter(spd__programme=programme), user, "spd__location").get(pk=muster_id)
            result["attendance"] = [row(a, "enrollment_id worker_id work_date present") for a in muster.attendance.order_by("work_date", "enrollment_id")]
            result["muster"] = row(muster, "spd_id year month maximum_days maximum_monthly_days maximum_total_days daily_wage status payroll_id")
            # who can be marked present: the members on the SPD's approved participant list, by household
            listed = {}
            for participant in PwpParticipant.objects.filter(
                    participant_list__spd_id=muster.spd_id, participant_list__status="APPROVED",
            ).select_related("individual", "enrollment__household").order_by(
                    "enrollment__household__code", "individual__last_name", "individual__first_name"):
                entry = listed.setdefault(participant.enrollment_id, {
                    "id": str(participant.enrollment_id), "code": participant.enrollment.household.code, "workers": []})
                entry["workers"].append(row(participant.individual, "first_name last_name dob"))
            result["participants"] = list(listed.values())
        object_ids = [programme.pk]
        if spd_id:
            object_ids.append(spds.get(pk=spd_id).pk)
        if muster_id:
            object_ids.append(muster.pk)
        result["events"] = [row(e, "object_id action from_status to_status comment created_at created_by_id")
            for e in PwpWorkflowEvent.objects.filter(object_id__in=object_ids).order_by("-created_at")[:100]]
        return result


def _place(location):
    names, seen = [], set()
    while location is not None and location.pk not in seen and len(names) < 4:
        seen.add(location.pk)
        names.append(location.name)
        location = location.parent
    return names


def _programme_row(programme, registered=None):
    result = row(programme, "code name benefit_plan_id location_id pmt_cutoff start_date end_date is_active")
    result["benefit_plan"] = f"{programme.benefit_plan.code} · {programme.benefit_plan.name}"
    result["location"] = ", ".join(_place(programme.location)) if programme.location_id else None
    result["paas"] = [dict(row(paa, "name code type"), id=paa.pk, label=location_label(paa))
                      for paa in sorted(registration_paas(programme), key=lambda paa: paa.name)]
    if registered is not None:
        result["registered"] = registered
    return result


def _households_with_members(groups):
    """Each household with its head and members (name, sex, age, role, disability, able to work)."""
    groups = list(groups)
    as_of = today()
    members = with_disability_flag(GroupIndividual.objects.filter(
        group__in=groups, is_deleted=False, individual__is_deleted=False,
    ), "individual__").select_related("individual").order_by("individual__last_name", "individual__first_name")
    by_group = {}
    for member in members:
        person = member.individual
        age = age_on(person.dob, as_of)
        by_group.setdefault(member.group_id, []).append({
            "id": str(person.pk), "first_name": person.first_name, "last_name": person.last_name,
            "gender": (person.json_ext or {}).get("gender") or "", "dob": str(person.dob) if person.dob else None,
            "age": age, "role": member.role or "", "disabled": member.disabled,
            "able": age is not None and WORKING_AGE[0] <= age <= WORKING_AGE[1] and not member.disabled,
        })
    result = []
    for group in groups:
        people = sorted(by_group.get(group.pk, []), key=lambda person: (person["role"] != "HEAD", person["last_name"] or ""))
        head = next((person for person in people if person["role"] == "HEAD"), None)
        result.append({
            "id": str(group.pk), "code": group.code, "pmt_score": (group.json_ext or {}).get("pmt_score_household"),
            "location_id": group.location_id, "place": _place(group.location),
            "head": " ".join(filter(None, [head["first_name"], head["last_name"]])) if head else "",
            "members": people,
        })
    return result


NUMBER = r"^-?[0-9]+(\.[0-9]+)?$"


def _json_number(key):
    return Case(When(**{f"json_ext__{key}__regex": NUMBER}, then=Cast(KeyTextTransform(key, "json_ext"), FloatField())),
                default=None, output_field=FloatField())


def above_cutoff(households, cutoff=None):
    """Households whose PMT score is strictly above `cutoff`, or above their own PMT cut-off when it is None."""
    households = households.annotate(pwp_score=_json_number("pmt_score_household"))
    if cutoff is not None:
        return households.filter(pwp_score__gt=float(cutoff))
    return households.annotate(pwp_cutoff=_json_number("pmt_cutoff_used")).filter(pwp_score__gt=F("pwp_cutoff"))


def _candidates_page(user, households, programme, search, first, offset):
    """One page of eligible households with members, and those an inactive plan enrolment blocks."""
    households = with_eligible_member(households)
    if search:
        households = households.filter(Q(code__icontains=search) | Q(groupindividuals__in=GroupIndividual.objects.filter(
            is_deleted=False, individual__is_deleted=False,
        ).filter(Q(individual__first_name__icontains=search) | Q(individual__last_name__icontains=search)))).distinct()
    total = households.count()
    page = list(households.select_related("location__parent__parent__parent").order_by("code", "pk")[offset:offset + first])
    rows = _households_with_members(page)
    for row_, group in zip(rows, page):
        cutoff = household_cutoff(programme, group) if programme is not None else household_cutoff(None, group)
        row_["cutoff"] = None if cutoff is None else str(cutoff)
    return total, rows


def _area_households(user, programme, paa_ids=None):
    """Registry households where the user's assigned location and the programme's approved locations overlap, optionally
    narrowed to some of the programme's locations; refuses with the reason when there are none."""
    area = RegistrationArea(user, programme).require()
    households = area.households(Group.objects.filter(is_deleted=False))
    if paa_ids:
        chosen = {int(pk) for pk in paa_ids}
        if not chosen <= {location.pk for location in area.approved}:
            raise ValidationError("Choose locations from the programme's registration area.")
        households = households.filter(under(chosen))
    return households


def _page(first, offset):
    first = 25 if first is None else first
    offset = 0 if offset is None else offset
    if not 1 <= first <= 100 or offset < 0:
        raise ValidationError("Ask for between 1 and 100 rows from a non-negative offset.")
    return first, offset


class PwpRegistrationQuery(graphene.ObjectType):
    pwp_programmes = GenericScalar(search=graphene.String(), benefit_plan_id=graphene.UUID())
    pwp_programme = GenericScalar(programme_id=graphene.UUID(required=True))
    pwp_registration_candidates = GenericScalar(
        programme_id=graphene.UUID(required=True), paa_ids=graphene.List(graphene.Int), search=graphene.String(),
        first=graphene.Int(), offset=graphene.Int(),
        description="Registry households that meet the programme's criteria and are not registered yet: in the chosen "
                    "PAAs, not enrolled in PCT, PMT score strictly above the programme cut-off, and at least one member "
                    "aged 18-65 without a recorded disability.")
    pwp_self_targeting_villages = GenericScalar(
        programme_id=graphene.UUID(), benefit_plan_id=graphene.UUID(),
        description="SRS FR 3.1.2: the villages (mitaa, shehia) of the user's registration area where the programme has "
                    "fewer than 10 enrolled households, so households may be self-targeted there, with how many each has.")
    pwp_self_targeting_candidates = GenericScalar(
        village_id=graphene.Int(required=True), programme_id=graphene.UUID(), benefit_plan_id=graphene.UUID(),
        search=graphene.String(), first=graphene.Int(), offset=graphene.Int(),
        description="Registry households of a low-coverage village not yet in the programme and not enrolled in PCT, "
                    "with a member aged 18-65 without a recorded disability; their PMT score is not a condition.")
    pwp_registered_households = GenericScalar(
        programme_id=graphene.UUID(required=True), search=graphene.String(), first=graphene.Int(), offset=graphene.Int())

    def resolve_pwp_programmes(self, info, search=None, benefit_plan_id=None):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        programmes = scoped(PwpProgramme.objects.filter(is_active=True), user).select_related(
            "benefit_plan", "location__parent").annotate(registered=Count("households"))
        if search:
            programmes = programmes.filter(Q(code__icontains=search) | Q(name__icontains=search))
        if benefit_plan_id:
            programmes = programmes.filter(benefit_plan_id=benefit_plan_id)
        return {
            "permissions": {"manage": user.has_perms(Config.gql_pwp_programme_manage_perms),
                            "capture": user.has_perms(Config.gql_pwp_capture_perms)},
            "programmes": [_programme_row(programme, programme.registered) for programme in programmes.order_by("name")[:200]],
        }

    def resolve_pwp_programme(self, info, programme_id):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        programme = programme_for(user, programme_id)
        registered = programme.households.count()
        return dict(_programme_row(programme, registered), registration_limit=MAX_REGISTERED_HOUSEHOLDS,
                    registration_remaining=max(0, MAX_REGISTERED_HOUSEHOLDS - registered),
                    registration_area=RegistrationArea(user, programme).as_dict(),
                    permissions={"manage": user.has_perms(Config.gql_pwp_programme_manage_perms),
                                 "capture": user.has_perms(Config.gql_pwp_capture_perms)})

    def resolve_pwp_registration_candidates(self, info, programme_id, paa_ids=None, search=None, first=None, offset=None):
        user = info.context.user
        require(user, "gql_pwp_capture_perms")
        first, offset = _page(first, offset)
        programme = programme_for(user, programme_id)
        households = _area_households(user, programme, paa_ids).exclude(pk__in=programme.households.values("household_id"))\
            .exclude(pk__in=pct_enrolled())
        total, rows = _candidates_page(user, above_cutoff(households, programme.pmt_cutoff), programme, search, first, offset)
        from social_protection.models import GroupBeneficiary
        blocked = dict(GroupBeneficiary.objects.filter(
            group_id__in=[row_["id"] for row_ in rows], benefit_plan_id=programme.benefit_plan_id, is_deleted=False,
        ).exclude(status="ACTIVE").values_list("group_id", "status"))
        for row_ in rows:
            status = blocked.get(UUID(row_["id"]))
            row_["blocked"] = status
        return {"total_count": total, "households": rows,
                "pmt_cutoff": None if programme.pmt_cutoff is None else str(programme.pmt_cutoff)}

    def resolve_pwp_self_targeting_villages(self, info, programme_id=None, benefit_plan_id=None):
        return resolve_self_targeting_villages(info.context.user, programme_id, benefit_plan_id)

    def resolve_pwp_self_targeting_candidates(self, info, village_id, programme_id=None, benefit_plan_id=None,
                                              search=None, first=None, offset=None):
        return resolve_self_targeting_candidates(info.context.user, village_id, programme_id, benefit_plan_id, search,
                                                 first, offset)

    def resolve_pwp_registered_households(self, info, programme_id, search=None, first=None, offset=None):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        first, offset = _page(first, offset)
        programme = programme_for(user, programme_id)
        enrollments = programme.households.filter(household__in=Group.get_queryset(None, user))
        if search:
            enrollments = enrollments.filter(household__code__icontains=search)
        total = enrollments.count()
        page = list(enrollments.select_related("household__location__parent__parent__parent", "beneficiary")
                    .order_by("household__code", "pk")[offset:offset + first])
        rows = _households_with_members([enrollment.household for enrollment in page])
        for row_, enrollment in zip(rows, page):
            row_.update(enrollment_id=str(enrollment.pk),
                        pmt_score=None if enrollment.pmt_score is None else str(enrollment.pmt_score),
                        cutoff_used=None if enrollment.cutoff_used is None else str(enrollment.cutoff_used),
                        targeting=enrollment.targeting, status=enrollment.beneficiary.status,
                        registered_at=enrollment.created_at.isoformat())
        return {"total_count": total, "households": rows}


def _self_targeting_programme(user, programme_id=None, benefit_plan_id=None):
    """The programme self-targeting registers into, given directly or by its household benefit plan."""
    require(user, "gql_pwp_capture_perms")
    if programme_id:
        return programme_for(user, programme_id)
    if not benefit_plan_id:
        raise ValidationError("Choose the programme.")
    programme = PwpProgramme.objects.filter(benefit_plan_id=benefit_plan_id, is_active=True).first()
    if programme is None:
        raise ValidationError("This benefit plan has no PWP programme yet: register targeted households first, or "
                              "set up its programme locations.")
    return programme


def resolve_self_targeting_villages(user, programme_id=None, benefit_plan_id=None):
    programme = _self_targeting_programme(user, programme_id, benefit_plan_id)
    area = RegistrationArea(user, programme).require()
    rows = []
    for village, enrolled in low_coverage_villages(programme, area):
        place = _place(village)
        rows.append({"id": village.pk, "name": village.name, "label": location_label(village),
                     "ward": place[1] if len(place) > 1 else "", "district": place[2] if len(place) > 2 else "",
                     "enrolled": enrolled, "open": SELF_TARGETING_BELOW - enrolled})
    return {"villages": rows, "below": SELF_TARGETING_BELOW}


def resolve_self_targeting_candidates(user, village_id, programme_id=None, benefit_plan_id=None, search=None,
                                      first=None, offset=None):
    first, offset = _page(first, offset)
    programme = _self_targeting_programme(user, programme_id, benefit_plan_id)
    area = RegistrationArea(user, programme).require()
    village = Location.objects.filter(pk=village_id, type="V", validity_to__isnull=True).filter(
        locations_under(area.ids)).first()
    if village is None:
        raise ValidationError("Choose a village of your registration area.")
    enrolled = enrolled_by_village(programme.benefit_plan_id, [village.pk]).get(village.pk, 0)
    from social_protection.models import GroupBeneficiary
    households = Group.objects.filter(is_deleted=False, location_id=village.pk)\
        .exclude(pk__in=programme.households.values("household_id"))\
        .exclude(pk__in=GroupBeneficiary.objects.filter(benefit_plan_id=programme.benefit_plan_id, is_deleted=False,
                                                        status="ACTIVE").values("group_id"))\
        .exclude(pk__in=pct_enrolled())
    total, rows = _candidates_page(user, households, programme, search, first, offset)
    blocked = dict(GroupBeneficiary.objects.filter(
        group_id__in=[row_["id"] for row_ in rows], benefit_plan_id=programme.benefit_plan_id, is_deleted=False,
    ).exclude(status="ACTIVE").values_list("group_id", "status"))
    for row_ in rows:
        row_["blocked"] = blocked.get(UUID(row_["id"]))
        row_["cutoff"] = None  # the cut-off is no condition for self-targeted households
    return {"total_count": total, "households": rows, "village": _location_row(village), "enrolled": enrolled,
            "open": max(0, SELF_TARGETING_BELOW - enrolled), "below": SELF_TARGETING_BELOW}


class PwpPlanRegistrationQuery(graphene.ObjectType):
    pwp_plan_registration = GenericScalar(
        benefit_plan_id=graphene.UUID(required=True),
        description="What a household benefit plan registers by: its PWP programme (if set up yet), the area the "
                    "signed-in user may register in (their assigned location within the programme's approved "
                    "locations, or why there is none) and the PMT cut-off rule.")
    pwp_plan_candidates = GenericScalar(
        benefit_plan_id=graphene.UUID(required=True), paa_ids=graphene.List(graphene.Int), search=graphene.String(),
        first=graphene.Int(), offset=graphene.Int(),
        description="Registry households in the user's registration area, not yet in the plan, with a PMT score strictly above "
                    "the cut-off (the programme's, or else each household's own) and a member aged 18-65 without a "
                    "recorded disability.")

    @staticmethod
    def _plan(user, benefit_plan_id):
        require(user, "gql_pwp_capture_perms")
        from social_protection.models import BenefitPlan
        plan = BenefitPlan.objects.get(pk=benefit_plan_id, is_deleted=False)
        if plan.type != "GROUP":
            raise ValidationError("Only household benefit plans register households.")
        # the programme itself is not location-scoped: what a facilitator sees is limited by the registration area
        programme = PwpProgramme.objects.filter(benefit_plan=plan, is_active=True).first()
        return plan, programme

    def resolve_pwp_plan_registration(self, info, benefit_plan_id):
        user = info.context.user
        plan, programme = PwpPlanRegistrationQuery._plan(user, benefit_plan_id)
        registered = programme.households.count() if programme else 0
        area = RegistrationArea(user, programme)
        pending = programme.location_changes.filter(status=PwpLocationChange.PENDING).exists() if programme else False
        return {
            "benefit_plan": {"id": str(plan.pk), "code": plan.code, "name": plan.name},
            "programme": _programme_row(programme, registered) if programme else None,
            "registration_area": area.as_dict(),
            "locations_change_pending": pending,
            "pmt_cutoff": None if programme is None or programme.pmt_cutoff is None else str(programme.pmt_cutoff),
            "working_age": list(WORKING_AGE),
            "registration_remaining": max(0, MAX_REGISTERED_HOUSEHOLDS - registered),
            "permissions": {"capture": True},
        }

    def resolve_pwp_plan_candidates(self, info, benefit_plan_id, paa_ids=None, search=None, first=None, offset=None):
        user = info.context.user
        first, offset = _page(first, offset)
        plan, programme = PwpPlanRegistrationQuery._plan(user, benefit_plan_id)
        from social_protection.models import GroupBeneficiary
        households = _area_households(user, programme, paa_ids).exclude(pk__in=GroupBeneficiary.objects.filter(
            benefit_plan=plan, is_deleted=False, status="ACTIVE").values("group_id")).exclude(pk__in=pct_enrolled())
        cutoff = programme.pmt_cutoff if programme else None
        total, rows = _candidates_page(user, above_cutoff(households, cutoff), programme, search, first, offset)
        blocked = dict(GroupBeneficiary.objects.filter(
            group_id__in=[row_["id"] for row_ in rows], benefit_plan=plan, is_deleted=False,
        ).exclude(status="ACTIVE").values_list("group_id", "status"))
        for row_ in rows:
            row_["blocked"] = blocked.get(UUID(row_["id"]))
        return {"total_count": total, "households": rows, "pmt_cutoff": None if cutoff is None else str(cutoff)}


def _location_row(location):
    return {"id": location.pk, "name": location.name, "code": location.code, "type": location.type,
            "type_label": LOCATION_TYPES.get(location.type, location.type), "label": location_label(location)}


def _user_name(user):
    if user is None:
        return ""
    interactive = getattr(user, "i_user", None)
    name = " ".join(filter(None, [getattr(interactive, "other_names", ""), getattr(interactive, "last_name", "")]))
    return name or user.username


def _change_row(change, viewer):
    proposed = list(change.locations.select_related(LINEAGE).order_by("type", "name"))
    previous = set(change.previous_location_ids or [])
    removed = Location.objects.filter(pk__in=previous - {loc.pk for loc in proposed}).select_related(LINEAGE).order_by("type", "name")
    return {
        "id": str(change.pk), "status": change.status, "note": change.note,
        "locations": [_location_row(loc) for loc in proposed],
        "added": [_location_row(loc) for loc in proposed if loc.pk not in previous],
        "removed": [_location_row(loc) for loc in removed],
        "submitted_by": _user_name(change.created_by), "submitted_at": change.created_at.isoformat(),
        "own": change.created_by_id == viewer.pk,
        "reviewed_by": _user_name(change.reviewed_by), "reviewed_at": change.reviewed_at.isoformat() if change.reviewed_at else None,
        "review_comment": change.review_comment,
    }


class PwpLocationQuery(graphene.ObjectType):
    pwp_location_programmes = GenericScalar(
        search=graphene.String(),
        description="Benefit plans with the locations they operate in and any change awaiting review.")
    pwp_programme_locations = GenericScalar(
        benefit_plan_id=graphene.UUID(required=True),
        description="A programme's approved operating locations, the change awaiting review and earlier decisions.")
    pwp_location_children = GenericScalar(
        parent_id=graphene.Int(), search=graphene.String(),
        description="Locations to choose from: the children of `parent_id` or, without it, the user's own top "
                    "locations (regions for administrators); with `search`, matching locations by name.")

    @staticmethod
    def _permissions(user):
        permissions = {"submit": user.has_perms(Config.gql_pwp_location_submit_perms),
                       "approve": user.has_perms(Config.gql_pwp_location_approve_perms)}
        if not any(permissions.values()):
            raise PermissionDenied("You do not have permission for this PWP operation.")
        return permissions

    def resolve_pwp_location_programmes(self, info, search=None):
        user = info.context.user
        permissions = PwpLocationQuery._permissions(user)
        from social_protection.models import BenefitPlan
        plans = BenefitPlan.objects.filter(is_deleted=False)
        if search:
            plans = plans.filter(Q(code__icontains=search) | Q(name__icontains=search))
        plans = list(plans.order_by("name")[:200])
        programmes = {programme.benefit_plan_id: programme for programme in
                      PwpProgramme.objects.filter(benefit_plan__in=plans).prefetch_related("operating_locations")}
        pending = {change.programme_id: change for change in PwpLocationChange.objects.filter(
            programme__in=programmes.values(), status=PwpLocationChange.PENDING).select_related("created_by")}
        rows = []
        for plan in plans:
            programme = programmes.get(plan.pk)
            change = pending.get(programme.pk) if programme else None
            rows.append({
                "benefit_plan_id": str(plan.pk), "code": plan.code, "name": plan.name, "type": plan.type,
                "programme_id": str(programme.pk) if programme else None,
                "approved": sorted(loc.name for loc in programme.operating_locations.all()) if programme else [],
                "pending": {"submitted_by": _user_name(change.created_by), "submitted_at": change.created_at.isoformat(),
                            "own": change.created_by_id == user.pk} if change else None,
            })
        return {"permissions": permissions, "programmes": rows}

    def resolve_pwp_programme_locations(self, info, benefit_plan_id):
        user = info.context.user
        permissions = PwpLocationQuery._permissions(user)
        from social_protection.models import BenefitPlan
        plan = BenefitPlan.objects.get(pk=benefit_plan_id, is_deleted=False)
        programme = PwpProgramme.objects.filter(benefit_plan=plan).first()
        changes = list(programme.location_changes.select_related("created_by", "reviewed_by").order_by("-created_at")[:20]) if programme else []
        pending = next((change for change in changes if change.status == PwpLocationChange.PENDING), None)
        return {
            "benefit_plan": {"id": str(plan.pk), "code": plan.code, "name": plan.name, "type": plan.type},
            "programme_id": str(programme.pk) if programme else None,
            "approved": [_location_row(loc) for loc in
                         (programme.operating_locations.select_related(LINEAGE).order_by("type", "name") if programme else [])],
            "pending": _change_row(pending, user) if pending else None,
            "history": [_change_row(change, user) for change in changes if change is not pending],
            "permissions": dict(permissions, review=permissions["approve"] and bool(pending) and pending.created_by_id != user.pk),
        }

    def resolve_pwp_location_children(self, info, parent_id=None, search=None):
        user = info.context.user
        PwpLocationQuery._permissions(user)
        assigned = assigned_locations(user)
        locations = Location.objects.filter(validity_to__isnull=True, type__in=LOCATION_TYPES)
        if assigned is not None:
            # only the user's own area: their assigned locations and what lies beneath them
            locations = locations.filter(_within_q([loc.pk for loc in assigned]))
        if search and search.strip():
            locations = locations.filter(name__icontains=search.strip())
        elif parent_id:
            locations = locations.filter(parent_id=parent_id)
        elif assigned is None:
            locations = locations.filter(type="R")
        else:
            locations = locations.filter(pk__in=[loc.pk for loc in assigned])
        locations = list(locations.select_related(LINEAGE).order_by("name")[:200])
        with_children = set(Location.objects.filter(validity_to__isnull=True, parent_id__in=[loc.pk for loc in locations])
                            .values_list("parent_id", flat=True).distinct())
        return {"locations": [dict(_location_row(loc), has_children=loc.pk in with_children) for loc in locations]}


def _within_q(ids):
    """Locations that are, or lie beneath, one of `ids`."""
    return (Q(pk__in=ids) | Q(parent_id__in=ids) | Q(parent__parent_id__in=ids)
            | Q(parent__parent__parent_id__in=ids))


class ExecutePwp(graphene.Mutation):
    class Arguments:
        action = graphene.String(required=True)
        data = GenericScalar(required=True)

    result = GenericScalar()

    @classmethod
    def mutate(cls, root, info, action, data):
        if not isinstance(data, dict):
            raise ValidationError("PWP data must be an object.")
        try:
            return cls(result=execute(info.context.user, action, data))
        except ObjectDoesNotExist:
            raise ValidationError("The requested PWP record is unavailable in your location scope.")
        except IntegrityError:
            raise ValidationError("This PWP record already exists or conflicts with another submission.")
        except (KeyError, ValueError, TypeError) as error:
            raise ValidationError(f"Invalid or missing PWP field: {error}")
