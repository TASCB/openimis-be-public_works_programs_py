"""Transactional PWP operations shared by web and mobile GraphQL clients."""
import calendar
import datetime
import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import BooleanField, Case, Count, Exists, Max, OuterRef, Q, Value, When
from django.utils import timezone
from individual.models import Group, GroupIndividual
from location.models import Location, LocationManager
from .apps import PublicWorksProgramsConfig as Config
from . import approvals, spd_sheet
from .workflow_models import (PwpProgramme, PwpWageSettings, PwpWorkingDaySettings, PwpHousehold, PwpSpd, PwpMuster,
                              PwpDailyAttendance, PwpWorkflowEvent, PwpLocationChange, PwpParticipantList,
                              PwpParticipant, PwpSector, PwpSectorChange, PwpMusterDay, PwpPayrollBatch,
                              PwpParticipantChange, PwpWageRate, PwpProgrammeMonth, PwpStaffAttendance)


MAX_REGISTERED_HOUSEHOLDS = 75_000


def require(user, key):
    """`key` is one Config rights setting, or a tuple of them of which any one is enough."""
    keys = key if isinstance(key, tuple) else (key,)
    if not user or not user.is_authenticated or not any(user.has_perms(getattr(Config, name)) for name in keys):
        raise PermissionDenied("You do not have permission for this PWP operation.")


def scoped(query, user, prefix="location"):
    if settings.ROW_SECURITY and not user.is_imis_admin:
        if not getattr(user, "_u", None):
            return query.none()
        query = query.filter(LocationManager().build_user_location_filter_query(user._u, prefix=prefix))
    return query


def within(location, ancestor_id):
    seen = set()
    while location and location.pk not in seen:
        if location.pk == ancestor_id:
            return True
        seen.add(location.pk)
        location = location.parent
    return False


def number(value, label, minimum=0):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < minimum:
            raise ValueError()
        return result
    except (ValueError, InvalidOperation):
        raise ValidationError(f"{label} must be a valid number of at least {minimum}.")


def spd_budget(data, sheet):
    """A subproject's budget: the total contribution of its data sheet when the sheet has a cost breakdown, else the
    budget given."""
    if "contributions" in sheet:
        return Decimal(sheet["contributions"]["total"])
    return number(data.get("budget"), "Budget")


def date(value):
    try:
        return datetime.date.fromisoformat(str(value))
    except (ValueError, TypeError):
        raise ValidationError("Enter a valid date (YYYY-MM-DD).")


def today():
    now = timezone.now()
    return timezone.localdate(now) if timezone.is_aware(now) else now.date()


def years_before(day, years):
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


# Survey (Washington Group style) answers kept on each person, in json_ext.raw or json_ext.
# 0 means no difficulty; a positive code (1, 2, 3...) records a difficulty; blank or a negative
# "missing" marker (-999999999) records nothing.
DISABILITY_FIELDS = (
    "disability_albinism", "disability_hearing", "disability_memory", "disability_mobility",
    "disability_mute", "disability_selfcare", "disability_visual",
)
POSITIVE_CODE = r"^\s*0*[1-9][0-9]*(\.0*)?\s*$"
WORKING_AGE = (18, 65)


def _disability_q(prefix):
    condition = Q()
    for field in DISABILITY_FIELDS:
        condition |= Q(**{f"{prefix}json_ext__raw__{field}__regex": POSITIVE_CODE})
        condition |= Q(**{f"{prefix}json_ext__{field}__regex": POSITIVE_CODE})
    return condition


def with_disability_flag(query, prefix=""):
    """Annotate `disabled`; a missing answer never matches, so it counts as no recorded disability."""
    return query.annotate(disabled=Case(When(_disability_q(prefix), then=Value(True)),
                                        default=Value(False), output_field=BooleanField()))


def has_disability(json_ext):
    import re
    json_ext = json_ext if isinstance(json_ext, dict) else {}
    raw = json_ext.get("raw") if isinstance(json_ext.get("raw"), dict) else {}
    return any(re.match(POSITIVE_CODE, str(source.get(field)))
               for source in (raw, json_ext) for field in DISABILITY_FIELDS if source.get(field) is not None)


def age_on(dob, day):
    return day.year - dob.year - ((day.month, day.day) < (dob.month, dob.day)) if dob else None


def with_eligible_member(households):
    """Households with at least one member aged 18-65 who has no recorded disability."""
    as_of = today()
    members = with_disability_flag(GroupIndividual.objects.filter(
        group_id=OuterRef("pk"), is_deleted=False, individual__is_deleted=False,
        individual__dob__gt=years_before(as_of, WORKING_AGE[1] + 1),
        individual__dob__lte=years_before(as_of, WORKING_AGE[0]),
    ), "individual__").filter(disabled=False)
    return households.filter(Exists(members))


# SRS FR 3.1.1: CS-PW households come from those targeted but not enrolled in PCT. A household that is an active (or
# suspended) beneficiary of the PCT benefit plan is enrolled in PCT, whatever its PMT score says.
PCT_ENROLLED_STATUSES = ("ACTIVE", "SUSPENDED")
# SRS FR 3.1.2: self-targeting is open in a village (mtaa, shehia) while the programme has fewer than this many
# enrolled households there, and a batch may bring it up to this many
SELF_TARGETING_BELOW = 10


def pct_enrolled():
    """The ids of households enrolled in PCT, as a subquery."""
    from individual.apps import IndividualConfig
    from social_protection.models import GroupBeneficiary
    code = getattr(IndividualConfig, "pct_benefit_plan_code", None)
    beneficiaries = GroupBeneficiary.objects.filter(benefit_plan__code=code, benefit_plan__is_deleted=False,
                                                    is_deleted=False, status__in=PCT_ENROLLED_STATUSES)
    return (beneficiaries if code else beneficiaries.none()).values("group_id")


def enrolled_by_village(benefit_plan_id, village_ids):
    """{village id: households enrolled (active) in the benefit plan there}."""
    from social_protection.models import GroupBeneficiary
    rows = GroupBeneficiary.objects.filter(benefit_plan_id=benefit_plan_id, is_deleted=False, status="ACTIVE",
                                           group__is_deleted=False, group__location_id__in=list(village_ids))
    return dict(rows.values("group__location_id").annotate(count=Count("id")).values_list("group__location_id", "count"))


def low_coverage_villages(programme, area):
    """The villages of the registration area where the programme has fewer than SELF_TARGETING_BELOW enrolled
    households: [(village, enrolled)], by name."""
    villages = list(Location.objects.filter(type="V", validity_to__isnull=True).filter(locations_under(area.ids))
                    .select_related(LINEAGE).order_by("name", "id"))
    counts = enrolled_by_village(programme.benefit_plan_id, [village.pk for village in villages])
    return [(village, counts.get(village.pk, 0)) for village in villages
            if counts.get(village.pk, 0) < SELF_TARGETING_BELOW]


def descendants(roots):
    locations = set(roots)
    while roots:
        roots = set(Location.objects.filter(parent_id__in=roots, validity_to__isnull=True)
                    .values_list("pk", flat=True)) - locations
        locations.update(roots)
    return locations


LOCATION_TYPES = {"R": "Region", "D": "District", "W": "Ward", "V": "Village"}
LINEAGE = "parent__parent__parent"


def lineage(location):
    """The location and its ancestors, nearest first (village, ward, district, region)."""
    chain, seen = [], set()
    while location is not None and location.pk not in seen:
        seen.add(location.pk)
        chain.append(location)
        location = location.parent
    return chain


def under(location_ids, prefix="location"):
    """Records whose location is one of `location_ids` or lies beneath one (a household's village is at most three
    levels below a region)."""
    ids = list(location_ids)
    condition, path = Q(**{f"{prefix}_id__in": ids}), prefix
    for _ in range(3):
        path += "__parent"
        condition |= Q(**{f"{path}_id__in": ids})
    return condition


def locations_under(location_ids):
    """Locations that are one of `location_ids` or lie beneath one (`under` for the Location model itself)."""
    ids = list(location_ids)
    condition = Q(id__in=ids)
    for path in ("parent", "parent__parent", "parent__parent__parent"):
        condition |= Q(**{f"{path}_id__in": ids})
    return condition


def operating_locations(programme):
    """Where a programme operates, as last approved; a pending change has no effect."""
    if programme is None:
        return []
    return list(programme.operating_locations.filter(validity_to__isnull=True).select_related(LINEAGE).order_by("type", "name"))


def registration_paas(programme):
    """The locations a programme registers households in: its approved operating locations."""
    return operating_locations(programme)


def assigned_locations(user):
    """The locations assigned to the signed-in account (any level, region to village), or None when the account may
    work everywhere: an administrator, or an installation without row security."""
    if not settings.ROW_SECURITY or getattr(user, "is_imis_admin", False) or getattr(user, "is_superuser", False):
        return None
    interactive = getattr(user, "i_user", None)
    if interactive is None:
        return []
    from location.models import UserDistrict
    return list(Location.objects.filter(validity_to__isnull=True, pk__in=UserDistrict.objects.filter(
        user=interactive, validity_to__isnull=True).values("location_id")).select_related(LINEAGE).order_by("type", "name"))


def overlapping(first, second):
    """The locations where two sets of locations overlap: each location of one set that lies within (or is) a
    location of the other. Nested locations are kept at their deepest level."""
    first_ids, second_ids = {loc.pk for loc in first}, {loc.pk for loc in second}
    result = {}
    for location in first:
        if any(ancestor.pk in second_ids for ancestor in lineage(location)):
            result[location.pk] = location
    for location in second:
        if any(ancestor.pk in first_ids for ancestor in lineage(location)):
            result[location.pk] = location
    # a location beneath another overlap location adds nothing
    return [location for location in result.values()
            if not any(ancestor.pk in result for ancestor in lineage(location)[1:])]


def location_label(location):
    """"Mbulumbulu (Ward), Karatu, Arusha"."""
    names = [loc.name for loc in lineage(location)]
    return f"{names[0]} ({LOCATION_TYPES.get(location.type, location.type)})" + "".join(f", {name}" for name in names[1:])


class RegistrationArea:
    """Where a user may register households for a programme: where their assigned location and the programme's
    approved operating locations overlap. `reason` says why there is nowhere."""

    def __init__(self, user, programme):
        self.approved = operating_locations(programme)
        self.assigned = assigned_locations(user)
        self.overlap = self.approved if self.assigned is None else overlapping(self.assigned, self.approved)
        if self.assigned == []:
            self.reason = "NO_ASSIGNMENT"
        elif not self.approved:
            self.reason = "NO_PROGRAMME_LOCATIONS"
        elif not self.overlap:
            self.reason = "NO_OVERLAP"
        else:
            self.reason = None

    @property
    def ids(self):
        return [location.pk for location in self.overlap]

    def households(self, query, prefix="location"):
        return query.filter(under(self.ids, prefix))

    @property
    def message(self):
        if self.reason == "NO_ASSIGNMENT":
            return ("Your account has no assigned location, so you cannot register households. Ask your system "
                    "administrator to assign the region, district, ward or village you work in.")
        if self.reason == "NO_PROGRAMME_LOCATIONS":
            return ("This programme has no approved operating locations yet, so households cannot be registered. A "
                    "programme manager must set them under Public Works → Programme locations, and another user must "
                    "approve them.")
        if self.reason == "NO_OVERLAP":
            return (f"Your assigned location ({'; '.join(location_label(loc) for loc in self.assigned)}) is outside "
                    f"the locations this programme operates in, so there are no households for you to register.")
        return ""

    def require(self):
        if self.reason:
            raise ValidationError(self.message)
        return self

    def as_dict(self):
        def rows(locations):
            return [{"id": loc.pk, "name": loc.name, "code": loc.code, "type": loc.type, "label": location_label(loc)}
                    for loc in locations]
        return {"assigned": None if self.assigned is None else rows(self.assigned), "approved": rows(self.approved),
                "overlap": rows(self.overlap), "reason": self.reason, "message": self.message}


def pmt_eligible(score, cutoff):
    """Equality is ineligible: this programme explicitly targets ABOVE cutoff."""
    return number(score, "Household PMT score") > number(cutoff, "PMT cutoff")


def household_cutoff(programme, household):
    """The programme's own cut-off, or else the one the household's latest PMT run used (`pmt_cutoff_used`)."""
    if programme is not None and programme.pmt_cutoff is not None:
        return programme.pmt_cutoff
    value = (household.json_ext or {}).get("pmt_cutoff_used")
    return None if value in (None, "") else number(value, "Household PMT cutoff")


def paa_region(districts):
    """The region a programme sits in: the one region of its PAAs, or the first PAA's when they span several."""
    regions = [district.parent for district in districts if district.parent is not None]
    return regions[0] if regions else None


def plan_programme(user, benefit_plan, districts, lock=False, households=True):
    """The PWP programme of a household benefit plan, set up on first use with the plan's name and dates.

    Its PMT cut-off stays empty, so each household is judged against its own PMT cut-off; the PAAs chosen at
    registration are added to its registration area. With `households=False` (setting up only where a plan operates)
    any type of plan may have one.
    """
    query = PwpProgramme.objects.filter(benefit_plan=benefit_plan)
    if lock:
        query = query.select_for_update()
    programme = query.first()
    if programme is None:
        if households and benefit_plan.type != "GROUP":
            raise ValidationError("Only household benefit plans register households.")
        from individual.apps import IndividualConfig
        if households and benefit_plan.code == getattr(IndividualConfig, "pct_benefit_plan_code", None):
            raise ValidationError("Select a dedicated PWP benefit programme, separate from PCT.")
        code, suffix = benefit_plan.code[:32], 1
        while PwpProgramme.objects.filter(code=code).exists():
            suffix += 1
            code = f"{benefit_plan.code[:28]}-{suffix}"
        start = benefit_plan.date_valid_from.date() if benefit_plan.date_valid_from else today()
        end = benefit_plan.date_valid_to.date() if benefit_plan.date_valid_to else start
        programme = PwpProgramme(created_by=user, benefit_plan=benefit_plan, code=code, name=benefit_plan.name,
                                 location=paa_region(districts), start_date=start, end_date=max(start, end))
        # no cut-off of its own: each household's own PMT cut-off applies; its location follows its approved
        # operating locations
        programme.full_clean(exclude=["pmt_cutoff", "location"])
        programme.save()
        event(user, programme, "create_programme", comment="Set up for the household benefit plan.")
    elif not programme.is_active:
        raise ValidationError("This PWP programme is inactive.")
    if programme.location_id is None and districts:
        programme.location = paa_region(districts)
        programme.save(update_fields=["location", "updated_at"])
    if districts:
        programme.registration_districts.add(*districts)
    return programme


def common_region(locations):
    regions = {ancestor.pk: ancestor for location in locations for ancestor in lineage(location) if ancestor.type == "R"}
    return next(iter(regions.values())) if len(regions) == 1 else None


def within_user_area(user, locations):
    """Each location lies within the user's assigned locations (always, for administrators)."""
    assigned = assigned_locations(user)
    if assigned is None:
        return True
    ids = {loc.pk for loc in assigned}
    return all(any(ancestor.pk in ids for ancestor in lineage(location)) for location in locations)


def propose_locations(user, programme, locations, note=""):
    """Submit a programme's operating locations for review (maker). They take effect only once approved."""
    if programme.location_changes.filter(status=PwpLocationChange.PENDING).exists():
        raise ValidationError("A change to this programme's locations is already awaiting review. Wait for the "
                              "decision, or withdraw it, before proposing another.")
    chosen = {location.pk: location for location in locations}
    # a location inside another chosen one adds nothing
    locations = [location for location in chosen.values()
                 if not any(ancestor.pk in chosen for ancestor in lineage(location)[1:])]
    if not locations:
        raise ValidationError("Choose at least one location where the programme operates.")
    current = sorted(programme.operating_locations.values_list("pk", flat=True))
    if sorted(location.pk for location in locations) == current:
        raise ValidationError("These are already the programme's approved locations.")
    change = PwpLocationChange.objects.create(created_by=user, programme=programme, previous_location_ids=current,
                                              note=str(note or "").strip())
    change.locations.set(locations)
    event(user, change, "submit_locations", comment=change.note)
    return change


def event(user, obj, action, previous="", comment=""):
    PwpWorkflowEvent.objects.create(created_by=user, object_id=obj.pk, action=action,
                                   from_status=previous, to_status=getattr(obj, "status", ""), comment=comment)


def programme_for(user, pk, lock=False):
    query = scoped(PwpProgramme.objects.all(), user)
    if lock:
        query = query.select_for_update()
    programme = query.get(pk=pk)
    if not programme.is_active:
        raise ValidationError("This PWP programme is inactive.")
    return programme


def inside_operating_locations(programme, location):
    """The location is, or lies beneath, one of the programme's approved working PAAs."""
    return any(within(location, paa.pk) for paa in operating_locations(programme))


def spd_households(spd):
    """The programme's active households at or below the SPD's location: a village SPD gets that village, a ward SPD
    every village in the ward. These are the only households an SPD can take participants from."""
    return PwpHousehold.objects.filter(
        under([spd.location_id], "household__location"), programme_id=spd.programme_id, household__is_deleted=False,
        beneficiary__is_deleted=False, beneficiary__status="ACTIVE")


def can_work(person, day):
    """Aged 18-65 on `day` with no recorded disability."""
    age = age_on(person.dob, day)
    return age is not None and WORKING_AGE[0] <= age <= WORKING_AGE[1] and not has_disability(person.json_ext)


def busy_elsewhere(spd, individual_ids):
    """Members already on another SPD's participant list of the same programme whose dates overlap this SPD's:
    {individual id: that SPD's name}. A household may send different members to several SPDs, a member only one."""
    taken = PwpParticipant.objects.filter(
        individual_id__in=list(individual_ids), participant_list__spd__programme_id=spd.programme_id,
        participant_list__spd__start_date__lte=spd.end_date, participant_list__spd__end_date__gte=spd.start_date,
    ).exclude(participant_list__spd=spd).filter(exited_on__isnull=True).values_list(
        "individual_id", "participant_list__spd__name")
    return {individual_id: name for individual_id, name in taken}


def save_participants(user, spd, participant_list, selections):
    """Replace the draft list with `selections`: [{enrollment_id, member_ids}], one entry per household."""
    if not isinstance(selections, list) or len(selections) > 5000:
        raise ValidationError("Provide the selected households as a list of at most 5,000.")
    enrollments = {str(item.pk): item for item in spd_households(spd).select_related("household").filter(
        pk__in=[str(entry.get("enrollment_id")) for entry in selections if isinstance(entry, dict)])}
    rows, seen = [], set()
    for entry in selections:
        enrollment = enrollments.get(str(entry.get("enrollment_id"))) if isinstance(entry, dict) else None
        if enrollment is None:
            raise ValidationError("Select households from the programme households at this SPD's location.")
        member_ids = entry.get("member_ids")
        if not isinstance(member_ids, list) or not member_ids:
            raise ValidationError(f"Choose at least one member of household {enrollment.household.code}.")
        members = {str(m.individual_id): m.individual for m in GroupIndividual.objects.select_related("individual").filter(
            group_id=enrollment.household_id, individual_id__in=[str(pk) for pk in member_ids], is_deleted=False,
            individual__is_deleted=False)}
        for member_id in member_ids:
            person = members.get(str(member_id))
            if person is None:
                raise ValidationError(f"A selected person is not a member of household {enrollment.household.code}.")
            if person.pk in seen:
                raise ValidationError("Select each member once.")
            if not can_work(person, spd.start_date):
                raise ValidationError(f"{person.first_name} {person.last_name} must be aged 18-65 on the SPD start date "
                                      f"with no recorded disability.")
            seen.add(person.pk)
            rows.append(PwpParticipant(created_by=user, participant_list=participant_list, enrollment=enrollment,
                                       individual=person))
    busy = busy_elsewhere(spd, seen)
    if busy:
        person = next(row.individual for row in rows if row.individual_id in busy)
        raise ValidationError(f"{person.first_name} {person.last_name} already works on {busy[person.pk]} in the same "
                              f"period.")
    participant_list.participants.all().delete()
    PwpParticipant.objects.bulk_create(rows)
    return len(rows)


def check_participants(spd, participant_list):
    """Before review: the list is not empty and every member still qualifies (programme status, age, other SPDs)."""
    participants = list(participant_list.participants.select_related("individual", "enrollment__beneficiary"))
    if not participants:
        raise ValidationError("Register at least one participant before submitting the list.")
    active = set(spd_households(spd).values_list("pk", flat=True))
    for participant in participants:
        person = participant.individual
        if participant.enrollment_id not in active:
            raise ValidationError(f"The household of {person.first_name} {person.last_name} is no longer an active "
                                  f"programme household here. Save the list again.")
        if person.is_deleted or not can_work(person, spd.start_date):
            raise ValidationError(f"{person.first_name} {person.last_name} no longer qualifies. Save the list again.")
    busy = busy_elsewhere(spd, [participant.individual_id for participant in participants])
    if busy:
        raise ValidationError("Some participants now work on another SPD in the same period. Save the list again.")


def sector_for(data):
    """The active sector a subproject is captured under: `sector_id`, or for older clients `sector` as code or name."""
    sectors = PwpSector.objects.filter(is_active=True)
    if data.get("sector_id"):
        sector = sectors.filter(pk=data["sector_id"]).first()
    else:
        text = str(data.get("sector") or "").strip()
        sector = sectors.filter(Q(code__iexact=text) | Q(name__iexact=text)).first() if text else None
    if sector is None:
        raise ValidationError("Choose an active sector from the list kept under Public Works → Sectors.")
    return sector


def _sector_values(sector):
    return {"code": sector.code, "name": sector.name, "description": sector.description, "is_active": sector.is_active,
            "data_sheet_fields": sector.data_sheet_fields or [], "assets": spd_sheet.sector_assets(sector)}


def _check_sector_names(code, name, sector_id=None, change_id=None):
    """No other sector, and no other pending proposal, uses the code or name."""
    clash = Q(code__iexact=code) | Q(name__iexact=name)
    if PwpSector.objects.filter(clash).exclude(pk=sector_id).exists():
        raise ValidationError("Another sector already uses this code or name.")
    pending = PwpSectorChange.objects.filter(clash, status=PwpSectorChange.PENDING)
    pending = pending.exclude(sector_id=sector_id) if sector_id else pending
    pending = pending.exclude(pk=change_id) if change_id else pending
    if pending.exists():
        raise ValidationError("A change awaiting review already proposes this code or name.")


def _propose_sector_removal(user, data):
    """Maker: propose deleting a sector no subproject uses. A sector in use is deactivated instead, so its
    subprojects keep it."""
    sector = PwpSector.objects.select_for_update().get(pk=data["id"])
    if sector.changes.filter(status=PwpSectorChange.PENDING).exists():
        raise ValidationError("A change to this sector is already awaiting review.")
    if sector.spds.exists():
        raise ValidationError("Subprojects are captured under this sector, so it cannot be deleted. Deactivate it instead.")
    values = _sector_values(sector)
    fields = {key: value for key, value in values.items() if key != "assets"}
    change = PwpSectorChange.objects.create(created_by=user, sector=sector, note=str(data.get("note") or "").strip(),
                                            previous=values, json_ext={"assets": values["assets"], "remove": True},
                                            **fields)
    event(user, change, "propose_sector_removal", comment=change.note)
    return {"id": str(change.pk), "status": change.status}


def propose_sector(user, data):
    """Maker: propose a new sector (no `id`), a change to one, or (`remove`) deleting an unused one. Nothing changes
    until another user approves."""
    if data.get("remove"):
        if not data.get("id"):
            raise ValidationError("Choose the sector to delete.")
        return _propose_sector_removal(user, data)
    code = str(data.get("code") or "").strip().upper()
    name = str(data.get("name") or "").strip()
    if not code or not name:
        raise ValidationError("A sector needs a code and a name.")
    if len(code) > 32 or len(name) > 100:
        raise ValidationError("Keep the code to 32 characters and the name to 100.")
    values = {"code": code, "name": name, "description": str(data.get("description") or "").strip(),
              "is_active": bool(data.get("is_active", True))}
    from .progress import clean_data_sheet_fields
    values["data_sheet_fields"] = clean_data_sheet_fields(data.get("data_sheet_fields"))
    sector = None
    assets = spd_sheet.clean_sector_assets(data.get("assets"))
    if data.get("id") and "data_sheet_fields" not in data:
        values["data_sheet_fields"] = PwpSector.objects.get(pk=data["id"]).data_sheet_fields or []
    if data.get("id") and "assets" not in data:
        assets = spd_sheet.sector_assets(PwpSector.objects.get(pk=data["id"]))
    values["assets"] = assets
    if data.get("id"):
        sector = PwpSector.objects.select_for_update().get(pk=data["id"])
        if sector.changes.filter(status=PwpSectorChange.PENDING).exists():
            raise ValidationError("A change to this sector is already awaiting review.")
        if _sector_values(sector) == values:
            raise ValidationError("Nothing was changed.")
    elif not values["is_active"]:
        raise ValidationError("A new sector starts active.")
    _check_sector_names(code, name, sector.pk if sector else None)
    fields = {key: value for key, value in values.items() if key != "assets"}
    change = PwpSectorChange.objects.create(created_by=user, sector=sector, note=str(data.get("note") or "").strip(),
                                            previous=_sector_values(sector) if sector else None,
                                            json_ext={"assets": values["assets"]}, **fields)
    event(user, change, "propose_sector", comment=change.note)
    return {"id": str(change.pk), "status": change.status}


def review_sector_change(user, data):
    """Checker: approve (the sector is created or updated) or return with comments."""
    change = PwpSectorChange.objects.select_for_update().get(pk=data["id"])
    if change.status != PwpSectorChange.PENDING:
        raise ValidationError("This change is no longer awaiting review.")
    if change.created_by_id == user.pk:
        raise ValidationError("You proposed this change, so another user must review it.")
    decision, comment = data.get("decision"), str(data.get("comment") or "").strip()
    if decision not in (PwpSectorChange.APPROVED, PwpSectorChange.RETURNED):
        raise ValidationError("Choose APPROVED or RETURNED.")
    if decision == PwpSectorChange.RETURNED and not comment:
        raise ValidationError("Explain what must change before returning it.")
    if decision == PwpSectorChange.APPROVED and (change.json_ext or {}).get("remove"):
        sector = PwpSector.objects.select_for_update().get(pk=change.sector_id)
        if sector.spds.exists():
            raise ValidationError("Subprojects were captured under this sector since the deletion was proposed. Return "
                                  "it and deactivate the sector instead.")
        # the proposals keep what the sector was (code, name, previous), so its history outlives it
        sector.changes.update(sector=None)
        change.sector = None
        sector.delete()
    elif decision == PwpSectorChange.APPROVED:
        _check_sector_names(change.code, change.name, change.sector_id, change.pk)
        sector = PwpSector.objects.select_for_update().get(pk=change.sector_id) if change.sector_id \
            else PwpSector(created_by=change.created_by)
        sector.code, sector.name, sector.description, sector.is_active, sector.data_sheet_fields = (
            change.code, change.name, change.description, change.is_active, change.data_sheet_fields or [])
        sector.json_ext = {**(sector.json_ext or {}), "assets": spd_sheet.sector_assets(change)}
        sector.full_clean()
        sector.save()
        change.sector = sector
    change.status, change.reviewed_by, change.reviewed_at, change.review_comment = (
        decision, user, timezone.now(), comment)
    change.save()
    event(user, change, "review_sector", PwpSectorChange.PENDING, comment)
    return {"id": str(change.pk), "status": change.status, "sector_id": str(change.sector_id) if change.sector_id else None}


def withdraw_sector_change(user, data):
    change = PwpSectorChange.objects.select_for_update().get(pk=data["id"])
    if change.status != PwpSectorChange.PENDING:
        raise ValidationError("This change is no longer awaiting review.")
    if change.created_by_id != user.pk:
        raise ValidationError("Only the user who proposed a change can withdraw it.")
    change.status = PwpSectorChange.WITHDRAWN
    change.save()
    event(user, change, "withdraw_sector", PwpSectorChange.PENDING)
    return {"id": str(change.pk), "status": change.status}


def listed_members(spd, on_date=None):
    """{enrollment id: set of individual ids} on the SPD's approved participant list; with `on_date`, only those
    working that day (a replacement from the day they join, a leaving member until the day before they leave)."""
    listed = {}
    participants = PwpParticipant.objects.filter(participant_list__spd=spd,
                                                 participant_list__status=PwpParticipantList.APPROVED)
    if on_date is not None:
        participants = participants.exclude(joined_on__gt=on_date).exclude(exited_on__lte=on_date)
    for enrollment_id, individual_id in participants.values_list("enrollment_id", "individual_id"):
        listed.setdefault(enrollment_id, set()).add(individual_id)
    return listed


def save_day(user, muster, data):
    """Record one working day of a muster roll: for each listed household the member who worked, or absent.

    Days are recorded in order (Day 1 to N). `complete` closes the day, which needs every listed household recorded;
    otherwise the day is saved as in progress. Older clients send no `day_number`: the date's day, or the next one,
    is used and completed.
    """
    if muster.status not in ("DRAFT", "RETURNED") or muster.payroll_id:
        raise ValidationError("Attendance is locked. Return the muster for correction first.")
    spd = muster.spd
    work_date = date(data["work_date"])
    if (work_date.year, work_date.month) != (muster.year, muster.month) or work_date > today() \
            or not spd.start_date <= work_date <= spd.end_date:
        raise ValidationError("Attendance must be within the muster month and SPD dates, and cannot be in the future.")
    on_date = muster.days.filter(work_date=work_date).first()
    if data.get("day_number") in (None, ""):
        used = set(muster.days.values_list("day_number", flat=True))
        day_number = on_date.day_number if on_date else next(
            (number for number in range(1, muster.maximum_days + 1) if number not in used), muster.maximum_days + 1)
        complete = bool(data.get("complete", True))
    else:
        day_number, complete = int(data["day_number"]), bool(data.get("complete", False))
    if not 1 <= day_number <= muster.maximum_days:
        raise ValidationError(f"This muster roll has {muster.maximum_days} working days; all are already recorded."
                              if data.get("day_number") in (None, "") else
                              f"Choose a day between Day 1 and Day {muster.maximum_days}.")
    if on_date and on_date.day_number != day_number:
        raise ValidationError(f"{work_date:%d %b %Y} is already Day {on_date.day_number} of this muster roll.")
    completed_before = set(muster.days.filter(day_number__lt=day_number, status=PwpMusterDay.COMPLETED)
                           .values_list("day_number", flat=True))
    missing = next((number for number in range(1, day_number) if number not in completed_before), None)
    if missing:
        raise ValidationError(f"Complete Day {missing} first: days are recorded in order.")
    if not complete and muster.days.filter(day_number__gt=day_number).exists():
        raise ValidationError(f"Later days are already recorded, so Day {day_number} must stay completed.")

    entries = data.get("entries") or []
    if not isinstance(entries, list) or len(entries) > 2000:
        raise ValidationError("Provide the households' attendance as a list.")
    listed = listed_members(spd, work_date)
    rows, seen = [], set()
    for entry in entries:
        enrollment = PwpHousehold.objects.select_related("household").get(
            pk=entry["enrollment_id"], programme_id=spd.programme_id, household__is_deleted=False,
            beneficiary__is_deleted=False, beneficiary__status="ACTIVE")
        if enrollment.pk not in listed:
            raise ValidationError(f"Household {enrollment.household.code} has no participant working on this SPD on "
                                  f"{work_date:%d %b %Y}.")
        if enrollment.pk in seen or not isinstance(entry.get("present"), bool):
            raise ValidationError("Provide each household once and mark present or absent.")
        seen.add(enrollment.pk)
        present = entry["present"]
        remarks = str(entry.get("remarks") or "").strip()
        if len(remarks) > 1000:
            raise ValidationError("Keep remarks to 1,000 characters.")
        worker = worker_for(enrollment, entry.get("worker_id"), work_date) if present else None
        if present:
            if worker.pk not in listed[enrollment.pk]:
                raise ValidationError(f"{worker.first_name} {worker.last_name} is not a registered participant of this SPD "
                                      f"on {work_date:%d %b %Y}.")
            name = f"{worker.first_name} {worker.last_name}"
            if PwpDailyAttendance.objects.filter(enrollment=enrollment, present=True, work_date=work_date).exclude(
                    muster=muster).exists():
                raise ValidationError(f"Household {enrollment.household.code} already worked on {work_date:%d %b %Y} at "
                                      f"another worksite.")
            worked = PwpDailyAttendance.objects.filter(worker=worker, present=True,
                                                       muster__spd__programme_id=spd.programme_id).exclude(
                muster=muster, work_date=work_date)
            if worked.count() >= muster.maximum_total_days:
                raise ValidationError(f"{name} has reached the programme limit of {muster.maximum_total_days} working days.")
            if worked.filter(work_date__year=muster.year, work_date__month=muster.month).count() >= muster.maximum_monthly_days:
                raise ValidationError(f"{name} has reached the monthly limit of {muster.maximum_monthly_days} working days.")
        rows.append(PwpDailyAttendance(created_by=user, muster=muster, enrollment=enrollment, worker=worker,
                                       work_date=work_date, present=present, remarks=remarks))
    if complete and set(listed) - seen:
        raise ValidationError(f"Record every household before completing Day {day_number}: "
                              f"{len(set(listed) - seen)} not recorded yet.")
    from . import cmc_lsp
    staff_rows = cmc_lsp.save_staff_day(user, muster, work_date, data.get("staff_entries") or [], complete)
    day = muster.days.filter(day_number=day_number).first()
    if day and day.work_date != work_date:
        muster.attendance.filter(work_date=day.work_date).delete()
        muster.staff_attendance.filter(work_date=day.work_date).delete()
    muster.attendance.filter(work_date=work_date).delete()
    muster.staff_attendance.filter(work_date=work_date).delete()
    PwpDailyAttendance.objects.bulk_create(rows)
    PwpStaffAttendance.objects.bulk_create(staff_rows)
    if day is None:
        day = PwpMusterDay(created_by=user, muster=muster, day_number=day_number)
    if data.get("lsp_id"):
        from .workflow_models import PwpLspAssignment
        assignment = PwpLspAssignment.objects.filter(lsp_id=data["lsp_id"], spd_id=spd.pk).select_related("lsp").first()
        if assignment is None:
            raise ValidationError("That LSP is not assigned to this subproject.")
        day.lsp = assignment.lsp
    day.work_date = work_date
    day.status = PwpMusterDay.COMPLETED if complete else PwpMusterDay.CAPTURED
    day.completed_at = timezone.now() if complete else None
    day.save()
    return day


def worker_for(enrollment, worker_id, work_date):
    membership = GroupIndividual.objects.select_related("individual").filter(
        group_id=enrollment.household_id, individual_id=worker_id, is_deleted=False,
        individual__is_deleted=False).first()
    if not membership or not membership.individual.dob:
        raise ValidationError("Select a household member with a recorded date of birth.")
    dob = membership.individual.dob
    age = work_date.year - dob.year - ((work_date.month, work_date.day) < (dob.month, dob.day))
    if not 18 <= age <= 65:
        raise ValidationError("PWP workers must be aged 18 to 65 on the work date.")
    return membership.individual


@transaction.atomic
def execute(user, action, data):
    permissions = {
        "update_wage_settings": "gql_pwp_settings_manage_perms",
        "delete_wage_rate": "gql_pwp_settings_manage_perms",
        "save_programme_month": "gql_pwp_settings_manage_perms",
        "delete_programme_month": "gql_pwp_settings_manage_perms",
        "generate_programme_months": "gql_pwp_settings_manage_perms",
        "update_working_day_settings": "gql_pwp_settings_manage_perms",
        "create_programme": "gql_pwp_programme_manage_perms",
        "configure_programme": "gql_pwp_programme_manage_perms",
        "update_registration_criteria": "gql_pwp_programme_manage_perms",
        "register_households": "gql_pwp_capture_perms",
        "register_plan_households": "gql_pwp_capture_perms",
        "submit_programme_locations": "gql_pwp_location_submit_perms",
        "withdraw_programme_locations": "gql_pwp_location_submit_perms",
        "review_programme_locations": "gql_pwp_location_approve_perms",
        "capture_spd": "gql_pwp_spd_capture_perms", "delete_spd": "gql_pwp_spd_capture_perms",
        "update_spd": "gql_pwp_spd_update_perms", "resubmit_spd": "gql_pwp_spd_update_perms",
        "create_muster": "gql_pwp_capture_perms", "save_attendance": "gql_pwp_capture_perms",
        "submit_muster": "gql_pwp_capture_perms", "generate_month_payroll": "gql_pwp_payroll_perms",
        # reviews: who signs each step is the approval flow's business (approvals.py), checked by the engine
        "review_spd": "gql_pwp_spd_search_perms", "review_participants": "gql_work_attendance_search_perms",
        "review_muster": "gql_work_attendance_search_perms",
        "review_participant_change": "gql_work_attendance_search_perms",
        "paa_spd": "gql_pwp_spd_search_perms", "tmu_spd": "gql_pwp_spd_search_perms",
        "paa_muster": "gql_work_attendance_search_perms", "tmu_muster": "gql_work_attendance_search_perms",
        "save_participants": "gql_pwp_capture_perms", "submit_participants": "gql_pwp_capture_perms",
        "raise_participant_change": "gql_pwp_capture_perms", "withdraw_participant_change": "gql_pwp_capture_perms",
        "paa_participant_change": "gql_work_attendance_search_perms",
        "tmu_participant_change": "gql_work_attendance_search_perms",
        "propose_sector": "gql_pwp_settings_manage_perms", "withdraw_sector_change": "gql_pwp_settings_manage_perms",
        "review_sector_change": "gql_pwp_sector_approve_perms",
        "paa_participants": "gql_work_attendance_search_perms", "tmu_participants": "gql_work_attendance_search_perms",
    }
    from . import cmc_lsp, progress, spd_attachments
    if action in spd_attachments.ACTIONS:
        require(user, spd_attachments.ACTIONS[action])
        return spd_attachments.execute(user, action, data)
    if action in cmc_lsp.ACTIONS:
        require(user, cmc_lsp.ACTIONS[action])
        return cmc_lsp.execute(user, action, data)
    if action in progress.ACTIONS:
        require(user, progress.ACTIONS[action])
        return progress.execute(user, action, data)
    from . import payments
    if action in payments.ACTIONS:
        require(user, payments.ACTIONS[action])
        return payments.execute(user, action, data)
    from . import reconciliation
    if action in reconciliation.ACTIONS:
        require(user, reconciliation.ACTIONS[action])
        return reconciliation.execute(user, action, data)
    if action not in permissions:
        raise ValidationError("Unknown PWP action.")
    if action != "save_attendance":
        # attendance: clerks (capture right) or the LSPs of the subproject, checked once the muster roll is known
        require(user, permissions[action])
    elif not (user and user.is_authenticated):
        raise PermissionDenied("You do not have permission for this PWP operation.")
    if action == "submit_programme_locations":
        from social_protection.models import BenefitPlan
        plan = BenefitPlan.objects.get(pk=data["benefit_plan_id"], is_deleted=False)
        ids = {int(pk) for pk in data.get("location_ids") or []}
        locations = list(Location.objects.filter(pk__in=ids, validity_to__isnull=True, type__in=LOCATION_TYPES)
                         .select_related(LINEAGE))
        if len(locations) != len(ids):
            raise ValidationError("One or more of the chosen locations no longer exist.")
        if not within_user_area(user, locations):
            raise ValidationError("Choose locations within your own assigned location.")
        programme = plan_programme(user, plan, [], lock=True, households=False)
        change = propose_locations(user, programme, locations, data.get("note", ""))
        return {"id": str(change.pk), "status": change.status, "programme_id": str(programme.pk)}
    if action in ("withdraw_programme_locations", "review_programme_locations"):
        change = PwpLocationChange.objects.select_for_update().select_related("programme").get(pk=data["id"])
        if change.status != PwpLocationChange.PENDING:
            raise ValidationError("This change has already been decided or withdrawn.")
        previous = change.status
        if action == "withdraw_programme_locations":
            if change.created_by_id != user.pk:
                raise PermissionDenied("Only the user who submitted this change can withdraw it.")
            change.status = PwpLocationChange.WITHDRAWN
        else:
            if change.created_by_id == user.pk:
                raise ValidationError("You submitted this change, so another user must review it.")
            decision, comment = data.get("decision"), str(data.get("comment", "")).strip()
            if decision not in (PwpLocationChange.APPROVED, PwpLocationChange.RETURNED):
                raise ValidationError("Choose APPROVED or RETURNED.")
            locations = list(change.locations.select_related(LINEAGE))
            if not within_user_area(user, locations):
                raise ValidationError("These locations are outside your own assigned location, so you cannot review them.")
            if decision == PwpLocationChange.RETURNED and not comment:
                raise ValidationError("Explain what the maker must change.")
            if decision == PwpLocationChange.APPROVED:
                programme = PwpProgramme.objects.select_for_update().get(pk=change.programme_id)
                programme.operating_locations.set(locations)
                if programme.location_id is None:
                    programme.location = common_region(locations)
                    programme.save(update_fields=["location", "updated_at"])
            change.status, change.review_comment = decision, comment
            change.reviewed_by, change.reviewed_at = user, timezone.now()
        change.save()
        event(user, change, action, previous, data.get("comment", ""))
        return {"id": str(change.pk), "status": change.status, "programme_id": str(change.programme_id)}
    if action == "update_wage_settings":
        return save_wage_rate(user, data)
    if action == "delete_wage_rate":
        return delete_wage_rate(user, data)
    if action in ("save_programme_month", "delete_programme_month", "generate_programme_months"):
        return programme_months_action(user, action, data)
    if action in ("update_wage_settings", "update_working_day_settings"):
        programme = programme_for(user, data["programme_id"], lock=True)
        model = PwpWageSettings if action == "update_wage_settings" else PwpWorkingDaySettings
        fields = ["daily_wage"] if model == PwpWageSettings else ["maximum_monthly_days", "maximum_total_days"]
        values = {}
        if model == PwpWageSettings:
            values["daily_wage"] = number(data["daily_wage"], "Daily wage", Decimal("0.01"))
        else:
            for field in fields:
                value = number(data[field], field.replace("_", " "), 1)
                if value != value.to_integral_value():
                    raise ValidationError("Working-day limits must be whole numbers.")
                values[field] = int(value)
            if values["maximum_monthly_days"] > 31 or not values["maximum_monthly_days"] <= values["maximum_total_days"] <= 32767:
                raise ValidationError("Monthly working days must be 1–31 and total working days must be between the monthly limit and 32767.")
        obj = model.objects.select_for_update().filter(programme=programme).first()
        before = {field: str(getattr(obj, field)) for field in fields} if obj else None
        if obj is None:
            obj = model(programme=programme, created_by=user)
        for field, value in values.items():
            setattr(obj, field, value)
        obj.full_clean()
        obj.save()
        event(user, programme, action, comment=json.dumps({"before": before, "after": {field: str(value) for field, value in values.items()}}))
        return {"id": str(obj.pk), "programme_id": str(programme.pk)}
    if action in ("create_programme", "configure_programme", "update_registration_criteria"):
        location = scoped(Location.objects.filter(validity_to__isnull=True), user, "pk").get(pk=data["location_id"])
        district_ids = {int(pk) for pk in data.get("registration_district_ids", [])}
        districts = list(scoped(Location.objects.filter(
            pk__in=district_ids, type="D", validity_to__isnull=True,
        ).select_related("parent"), user, "pk"))
        if len(districts) != len(district_ids) or any(not within(district, location.pk) for district in districts):
            raise ValidationError("Select PAAs or districts within the programme location and your location scope.")
        cutoff = number(data["pmt_cutoff"], "PMT cutoff")
        if cutoff > 50:
            raise ValidationError("PMT cutoff must be between 0 and 50.")
        if action != "create_programme":
            if action == "configure_programme":
                obj = PwpProgramme.objects.select_for_update().get(
                    pk=data["programme_id"], is_active=False, location__isnull=True, pmt_cutoff__isnull=True,
                )
            else:
                obj = programme_for(user, data["programme_id"], lock=True)
                if not getattr(obj.benefit_plan, "uses_public_works_registration", False):
                    raise ValidationError("Open the native Public Works programme to edit its registration criteria.")
                if location.pk != obj.location_id and (obj.households.exists() or obj.spds.exists()):
                    raise ValidationError("The programme location is fixed after registration or SPD capture begins.")
            if not districts and location.type != "D":
                raise ValidationError("Select at least one eligible PAA or district.")
            previous_criteria = {
                "location_id": obj.location_id, "pmt_cutoff": str(obj.pmt_cutoff),
                "district_ids": list(obj.registration_districts.order_by("pk").values_list("pk", flat=True)),
            }
            obj.location = location
            obj.pmt_cutoff = cutoff
            obj.is_active = True
            obj.full_clean()
            obj.save(update_fields=["location", "pmt_cutoff", "is_active", "updated_at"])
        else:
            start, end = date(data["start_date"]), date(data["end_date"])
            if start > end:
                raise ValidationError("Programme end date must be on or after its start date.")
            if not str(data.get("name", "")).strip() or not str(data.get("code", "")).strip():
                raise ValidationError("Programme code and name are required.")
            from social_protection.models import BenefitPlan
            benefit_plan = BenefitPlan.objects.get(pk=data["benefit_plan_id"], is_deleted=False, type="GROUP")
            from individual.apps import IndividualConfig
            if benefit_plan.code == getattr(IndividualConfig, "pct_benefit_plan_code", None):
                raise ValidationError("Select a dedicated PWP benefit programme, separate from PCT.")
            obj = PwpProgramme(created_by=user, benefit_plan=benefit_plan, code=data["code"], name=data["name"],
                location=location, start_date=start, end_date=end, pmt_cutoff=cutoff)
            obj.full_clean()
            obj.save()
        obj.registration_districts.set(districts)
        # where the programme operates is proposed for review like any other location change
        proposed = districts or [location]
        if sorted(loc.pk for loc in proposed) != sorted(obj.operating_locations.values_list("pk", flat=True)):
            propose_locations(user, obj, proposed, "Proposed with the programme's registration criteria.")
        if action == "update_registration_criteria":
            event(user, obj, action, comment=json.dumps(previous_criteria))
            return {"id": str(obj.pk)}
    elif action in ("register_households", "register_plan_households"):
        if action == "register_plan_households":
            from social_protection.models import BenefitPlan
            plan = BenefitPlan.objects.get(pk=data["benefit_plan_id"], is_deleted=False)
            if plan.type != "GROUP":
                raise ValidationError("Only household benefit plans register households.")
            programme = PwpProgramme.objects.select_for_update().filter(benefit_plan=plan).first()
            if programme is not None and not programme.is_active:
                raise ValidationError("This PWP programme is inactive.")
        else:
            programme = programme_for(user, data["programme_id"], lock=True)
        # only where the facilitator's assigned location and the programme's approved locations overlap
        area = RegistrationArea(user, programme).require()
        ids = {UUID(str(pk)) for pk in data["household_ids"]}
        if not ids or len(ids) > 500:
            raise ValidationError("Select between 1 and 500 households.")
        households = list(Group.objects.select_for_update().filter(pk__in=ids, is_deleted=False))
        if len(households) != len(ids):
            raise ValidationError("One or more households no longer exist.")
        targeting = data.get("targeting") or PwpHousehold.PCT_TARGETED
        if targeting not in dict(PwpHousehold.TARGETING):
            raise ValidationError("Choose how the households were targeted.")
        self_targeted = targeting == PwpHousehold.SELF_TARGETED
        inside = set(area.households(Group.objects.filter(pk__in=ids)).values_list("pk", flat=True))
        outside = sorted(household.code for household in households if household.pk not in inside)
        if outside:
            raise ValidationError(f"Household {outside[0]} is outside the area you can register in: where your "
                                  f"assigned location and the programme's approved locations overlap.")
        registered = set(programme.households.filter(household_id__in=ids).values_list("household_id", flat=True))
        new_ids = ids - registered
        in_pct = sorted(Group.objects.filter(pk__in=new_ids).filter(pk__in=pct_enrolled()).values_list("code", flat=True))
        if in_pct:
            raise ValidationError(f"Household {in_pct[0]} is enrolled in PCT. CS-PW households come from those "
                                  f"targeted but not enrolled in PCT.")
        if self_targeted:
            new = [household for household in households if household.pk in new_ids]
            villages = {household.location_id for household in new}
            names = dict(Location.objects.filter(pk__in=villages, type="V").values_list("pk", "name"))
            not_village = [household.code for household in new if household.location_id not in names]
            if not_village:
                raise ValidationError(f"Household {not_village[0]} is not in a village, mtaa or shehia, so it cannot "
                                      f"be self-targeted.")
            enrolled = enrolled_by_village(programme.benefit_plan_id, villages)
            for village in sorted(villages, key=lambda pk: names.get(pk, "")):
                adding = sum(1 for household in new if household.location_id == village)
                already = enrolled.get(village, 0)
                if already >= SELF_TARGETING_BELOW:
                    raise ValidationError(f"{names.get(village)} already has {already} enrolled households. "
                                          f"Self-targeting is for villages with fewer than {SELF_TARGETING_BELOW}.")
                if already + adding > SELF_TARGETING_BELOW:
                    raise ValidationError(f"{names.get(village)} has {already} enrolled households: self-target at "
                                          f"most {SELF_TARGETING_BELOW - already} more there.")
        if new_ids and programme.households.count() + len(new_ids) > MAX_REGISTERED_HOUSEHOLDS:
            raise ValidationError(f"A programme can register at most {MAX_REGISTERED_HOUSEHOLDS:,} households.")
        households_with_workers = set(with_eligible_member(Group.objects.filter(pk__in=new_ids)).values_list("pk", flat=True))
        from social_protection.models import GroupBeneficiary
        for household in households:
            if household.pk in registered:
                continue
            score = (household.json_ext or {}).get("pmt_score_household")
            cutoff = household_cutoff(programme, household)
            if self_targeted:
                # the PMT score is no condition here: it is kept when there is one
                try:
                    score = number(score, "Household PMT score", minimum=-10 ** 6)
                except ValidationError:
                    score = None
            elif cutoff is None or not pmt_eligible(score, cutoff):
                raise ValidationError(f"Household {household.code} must be strictly above its PMT cutoff.")
            if household.pk not in households_with_workers:
                raise ValidationError(f"Household {household.code} must have a member aged 18–65 without a recorded disability.")
            beneficiary = GroupBeneficiary.objects.filter(group=household, benefit_plan=programme.benefit_plan, is_deleted=False).first()
            if beneficiary and beneficiary.status != "ACTIVE":
                raise ValidationError(f"Household {household.code} has an inactive programme enrolment. Resolve it before registration.")
            if not beneficiary:
                beneficiary = GroupBeneficiary(group=household, benefit_plan=programme.benefit_plan,
                    status="ACTIVE", json_ext={"pwp_programme_id": str(programme.pk), "pmt_score": str(score), "pmt_cutoff": str(cutoff),
                                               "targeting_source": targeting})
                beneficiary.save(user=user)
            elif not (beneficiary.json_ext or {}).get("targeting_source"):
                beneficiary.json_ext = dict(beneficiary.json_ext or {}, targeting_source=targeting)
                beneficiary.save(user=user)
            obj, created = PwpHousehold.objects.get_or_create(programme=programme, household=household,
                defaults={"created_by": user, "beneficiary": beneficiary, "pmt_score": score, "cutoff_used": cutoff,
                          "targeting": targeting})
            if created:
                event(user, obj, action, comment="Self-targeted" if self_targeted else "")
        return {"registered": len(households), "programme_id": str(programme.pk), "targeting": targeting}
    elif action == "capture_spd":
        programme = programme_for(user, data["programme_id"], lock=True)
        reference = UUID(str(data["client_reference"]))
        existing = PwpSpd.objects.filter(client_reference=reference).first()
        if existing:
            if existing.created_by_id != user.pk or existing.programme_id != programme.pk:
                raise PermissionDenied("This submission reference belongs to another capture.")
            return {"id": str(existing.pk), "status": existing.status}
        location = scoped(Location.objects.filter(validity_to__isnull=True), user, "pk").get(pk=data["location_id"])
        start, end = date(data["start_date"]), date(data["end_date"])
        if not inside_operating_locations(programme, location):
            raise ValidationError("The SPD location must be inside one of the programme's approved working PAAs.")
        if not programme.start_date <= start <= end <= programme.end_date:
            raise ValidationError("SPD dates must fall within the programme.")
        if not programme.households.filter(under([location.pk], "household__location")).exists():
            raise ValidationError("Register programme households at the SPD location before capturing SPDs.")
        source = data.get("capture_source", "WEB")
        if source not in ("WEB", "MOBILE") or not str(data.get("name", "")).strip():
            raise ValidationError("Name and valid capture source are required.")
        sector = sector_for(data)
        details = progress.check_details(sector, data.get("details", {}))
        sheet = spd_sheet.clean_sheet(data.get("sheet"), sector=sector)
        # the year it is planned in; a capture without one (the mobile app) takes the year its work starts in
        year = spd_sheet.clean_financial_year(data["financial_year"], programme) if data.get("financial_year") \
            else spd_sheet.financial_year_of(start)
        json_ext = {"financial_year": year, "sheet": sheet}
        obj = PwpSpd.objects.create(created_by=user, programme=programme, location=location,
            name=data["name"], sector=sector, description=data.get("description", ""),
            start_date=start, end_date=end, budget=spd_budget(data, sheet),
            capture_source=source, client_reference=reference, details=details, json_ext=json_ext)
        approvals.start_review(user, obj)
        obj.save(update_fields=["status", "approval_request", "updated_at"])
    elif action.endswith("_spd"):
        obj = scoped(PwpSpd.objects.select_for_update(), user).get(pk=data["id"])
        previous = obj.status
        if action in ("paa_spd", "tmu_spd", "review_spd"):
            obj = approvals.decide(user, obj, data.get("decision"), data.get("comment"))
            return {"id": str(obj.pk), "status": obj.status}
        if action == "delete_spd":
            if previous == "APPROVED":
                raise ValidationError("An approved subproject cannot be deleted: its participants and attendance "
                                      "depend on it.")
            if PwpParticipantList.objects.filter(spd=obj).exists() or obj.musters.exists():
                raise ValidationError("This subproject has participants or muster rolls and cannot be deleted.")
            event(user, obj, action, previous, f"Deleted {obj.name}")
            approvals.cancel_open(user, obj)
            obj.delete()
            return {"id": str(data["id"]), "deleted": True}
        if action in ("resubmit_spd", "update_spd"):
            if action == "resubmit_spd" and previous != "RETURNED":
                raise ValidationError("Only returned SPDs can be resubmitted.")
            if previous == "APPROVED":
                raise ValidationError("An approved subproject cannot be edited: its participants and attendance "
                                      "depend on it.")
            # The programme stays; an edit may move the subproject within the programme's working PAAs.
            if data.get("location_id") not in (None, "") and str(data["location_id"]) != str(obj.location_id):
                location = scoped(Location.objects.filter(validity_to__isnull=True), user, "pk").get(pk=data["location_id"])
                if not inside_operating_locations(obj.programme, location):
                    raise ValidationError("The SPD location must be inside one of the programme's approved working PAAs.")
                if not obj.programme.households.filter(under([location.pk], "household__location")).exists():
                    raise ValidationError("Register programme households at the SPD location first.")
                obj.location = location
            for field in ("name", "description", "details"):
                if field in data:
                    setattr(obj, field, data[field])
            if (data.get("sector_id") and str(data["sector_id"]) != str(obj.sector_id)) or \
                    (not data.get("sector_id") and data.get("sector") and str(data["sector"]).strip().lower()
                     not in (obj.sector.code.lower(), obj.sector.name.lower())):
                obj.sector = sector_for(data)
            if not obj.name.strip() or not isinstance(obj.details, dict):
                raise ValidationError("Name and valid details are required.")
            progress.check_details(obj.sector, obj.details)
            obj.json_ext = dict(obj.json_ext or {})
            if data.get("financial_year"):
                obj.json_ext["financial_year"] = spd_sheet.clean_financial_year(data["financial_year"], obj.programme)
            if data.get("sheet") not in (None, ""):
                obj.json_ext["sheet"] = spd_sheet.clean_sheet(data["sheet"], spd_sheet.sheet_of(obj), sector=obj.sector)
            if "budget" in data or "contributions" in (data.get("sheet") or {}):
                obj.budget = spd_budget(data, spd_sheet.sheet_of(obj) if "contributions" in (data.get("sheet") or {})
                                        else {})
            start = date(data.get("start_date", obj.start_date))
            end = date(data.get("end_date", obj.end_date))
            if not obj.programme.start_date <= start <= end <= obj.programme.end_date:
                raise ValidationError("SPD dates must fall within the programme.")
            obj.start_date, obj.end_date = start, end
            # whatever was approved before the edit no longer stands: the review starts again
            approvals.start_review(user, obj)
        obj.full_clean()
        obj.save()
        event(user, obj, action, previous, data.get("comment", ""))
        return {"id": str(obj.pk), "status": obj.status}
    elif action == "propose_sector":
        return propose_sector(user, data)
    elif action == "review_sector_change":
        return review_sector_change(user, data)
    elif action == "withdraw_sector_change":
        return withdraw_sector_change(user, data)
    elif action in ("save_participants", "submit_participants"):
        spd = scoped(PwpSpd.objects.select_for_update(), user).get(pk=data["spd_id"])
        if spd.status != "APPROVED":
            raise ValidationError("PAA and TMU must approve the SPD before participants are registered.")
        programme_for(user, spd.programme_id)
        participant_list, _ = PwpParticipantList.objects.get_or_create(spd=spd, defaults={"created_by": user})
        participant_list = PwpParticipantList.objects.select_for_update().get(pk=participant_list.pk)
        if participant_list.status not in PwpParticipantList.EDITABLE:
            raise ValidationError("The participant list is under review or approved and cannot be changed.")
        previous = participant_list.status
        if action == "save_participants":
            count = save_participants(user, spd, participant_list, data.get("selections"))
            participant_list.save()
            event(user, participant_list, action, previous, f"{count} participants")
            return {"id": str(participant_list.pk), "status": participant_list.status, "participants": count}
        check_participants(spd, participant_list)
        approvals.start_review(user, participant_list)
        participant_list.save()
        event(user, participant_list, action, previous, data.get("comment", ""))
        return {"id": str(participant_list.pk), "status": participant_list.status}
    elif action in ("paa_participants", "tmu_participants", "review_participants"):
        participant_list = scoped(PwpParticipantList.objects.select_for_update(), user, "spd__location").get(
            spd_id=data["spd_id"])
        participant_list = approvals.decide(user, participant_list, data.get("decision"), data.get("comment"))
        return {"id": str(participant_list.pk), "status": participant_list.status}
    elif action == "generate_month_payroll":
        return generate_month_payroll(user, data)
    elif action == "raise_participant_change":
        return raise_participant_change(user, data)
    elif action in ("paa_participant_change", "tmu_participant_change", "review_participant_change",
                    "withdraw_participant_change"):
        return decide_participant_change(user, action, data)
    elif action == "create_muster":
        spd = scoped(PwpSpd.objects.select_for_update(), user).get(pk=data["spd_id"])
        if spd.status != "APPROVED":
            raise ValidationError("PAA and TMU must approve SPDs before attendance can start.")
        if not PwpParticipantList.objects.filter(spd=spd, status=PwpParticipantList.APPROVED).exists():
            raise ValidationError("Approve the SPD's participant list before creating muster rolls.")
        progress.require_open(spd)
        year, month = int(data["year"]), int(data["month"])
        if not 2020 <= year <= 2100 or not 1 <= month <= 12:
            raise ValidationError("Select a valid attendance month and year.")
        first = datetime.date(year, month, 1)
        last = datetime.date(year, month, calendar.monthrange(year, month)[1])
        if first > spd.end_date or last < spd.start_date:
            raise ValidationError("The muster month must overlap SPD implementation dates.")
        # Retry returns the original snapshot even if settings were changed later.
        existing = PwpMuster.objects.filter(spd=spd, year=year, month=month).first()
        if existing:
            return {"id": str(existing.pk), "status": existing.status}
        programme_for(user, spd.programme_id, lock=True)
        wage = rate_for(spd.programme_id, year, month)
        limits = PwpWorkingDaySettings.objects.filter(programme_id=spd.programme_id).first()
        programme_month = None
        if PwpProgrammeMonth.objects.filter(programme_id=spd.programme_id).exists():
            programme_month = PwpProgrammeMonth.objects.filter(programme_id=spd.programme_id, year=year, month=month,
                                                               is_active=True).first()
            if programme_month is None:
                raise ValidationError(f"{first:%B %Y} is not one of the programme's active months. Choose a programme "
                                      f"month, or add it under Public Works → Wage & working days.")
        if wage is None or limits is None:
            raise ValidationError("A PWP settings administrator must configure this programme’s wage rate and working-day limits before muster rolls can be created.")
        days = min(limits.maximum_monthly_days, (min(last, spd.end_date) - max(first, spd.start_date)).days + 1)
        if data.get("working_days") not in (None, ""):
            chosen = int(data["working_days"])
            if not 1 <= chosen <= days:
                raise ValidationError(f"Choose between 1 and {days} working days for this month.")
            days = chosen
        obj, created = PwpMuster.objects.get_or_create(spd=spd, year=year, month=month,
            defaults={"created_by": user, "maximum_days": days, "daily_wage": wage, "programme_month": programme_month,
                      "cmc_daily_wage": cmc_lsp.staff_rate_for(spd.programme_id, "CMC", year, month),
                      "lsp_daily_wage": cmc_lsp.staff_rate_for(spd.programme_id, "LSP", year, month),
                      "maximum_monthly_days": limits.maximum_monthly_days, "maximum_total_days": limits.maximum_total_days})
        if not created:
            return {"id": str(obj.pk), "status": obj.status}
        progress.mark_started(spd)
    else:
        if action == "save_attendance":
            muster = PwpMuster.objects.select_related("spd").get(pk=data["id"])
            lsp = cmc_lsp.require_attendance_capture(user, muster)
            if lsp is not None:
                data = dict(data, lsp_id=str(lsp.pk))
        obj = scoped(PwpMuster.objects.select_for_update(), user, "spd__location").get(pk=data["id"])
        # Serialize attendance across all worksites in a programme for day/cap checks.
        programme_for(user, obj.spd.programme_id, lock=True)
        previous = obj.status
        if action in ("paa_muster", "tmu_muster", "review_muster"):
            if obj.payroll_id:
                raise ValidationError("Attendance is already included in payroll.")
            obj = approvals.decide(user, obj, data.get("decision"), data.get("comment"))
            return {"id": str(obj.pk), "status": obj.status, "payroll_id": None}
        if action == "save_attendance":
            day = save_day(user, obj, data)
            data = dict(data, comment=f"Day {day.day_number} · {day.work_date:%d %b %Y} · "
                                      f"{'completed' if day.status == PwpMusterDay.COMPLETED else 'in progress'}")
        elif action == "submit_muster":
            if obj.status not in ("DRAFT", "RETURNED") or not obj.attendance.exists():
                raise ValidationError("Capture attendance before submitting a draft or returned muster.")
            completed = obj.days.filter(status=PwpMusterDay.COMPLETED).count()
            if completed < obj.maximum_days:
                raise ValidationError(f"Complete all {obj.maximum_days} working days before submitting "
                                      f"({completed} completed so far).")
            progress.require_baseline(obj)
            approvals.start_review(user, obj)
        obj.full_clean()
        obj.save()
        event(user, obj, action, previous, data.get("comment", ""))
        return {"id": str(obj.pk), "status": obj.status, "payroll_id": str(obj.payroll_id) if obj.payroll_id else None}
    obj.full_clean()
    event(user, obj, action)
    return {"id": str(obj.pk), "status": getattr(obj, "status", None)}


def region_of(location):
    """The region a location lies in (itself when it is one)."""
    return next((place for place in lineage(location) if place.type == "R"), None)


def period_musters(programme_id, year, month):
    """Every muster roll of the programme's subprojects for that month, in every location and whoever can see them: a
    payroll is complete only if none is left out."""
    return PwpMuster.objects.filter(spd__programme_id=programme_id, year=year, month=month)


def generate_month_payroll(user, data):
    """One payroll for a programme's month, covering every location, through the existing payroll approval, payment
    and reconciliation pipeline. Every muster roll of that month must be approved first, because a month can never be
    paid twice. Each household is paid once, for its present days on all those muster rolls, at each roll's own daily
    wage, through its primary recipient or head."""
    from contribution_plan.models import PaymentPlan
    from django.contrib.contenttypes.models import ContentType
    from payment_cycle.models import PaymentCycle
    from payroll.models import BenefitConsumption, PaymentPoint, Payroll, PayrollBenefitConsumption
    from payroll.payments_registry import PaymentMethodStorage
    from social_protection.models import BenefitPlan

    programme = programme_for(user, data["programme_id"], lock=True)
    year, month = int(data["year"]), int(data["month"])
    label = f"{datetime.date(year, month, 1):%B %Y}"
    if PwpPayrollBatch.objects.filter(programme=programme, year=year, month=month).exists():
        raise ValidationError(f"The {label} payroll of {programme.code} already exists. A month is paid once.")
    musters = list(period_musters(programme.pk, year, month).select_for_update(of=("self",)).select_related("spd"))
    still_open = [muster.spd.name for muster in musters if muster.status != "APPROVED"]
    if still_open:
        raise ValidationError(f"Every {label} muster roll must be approved first; still open: "
                              f"{', '.join(still_open[:5])}{' and more' if len(still_open) > 5 else ''}.")
    if not musters:
        raise ValidationError(f"There is no {label} muster roll to pay.")
    if any(muster.payroll_id for muster in musters):
        raise ValidationError(f"Some {label} muster rolls are already in a payroll.")
    # the region of each muster roll, kept on each payment line so a month's payroll can still be read by place
    regions = {}
    for muster in musters:
        region = region_of(muster.spd.location)
        regions[str(muster.pk)] = region.name if region else ""
    # and its PAA: each PAA reviews the lines earned in its subprojects (SRS FR 3.1.14)
    from . import payments
    paas = payments.muster_paas(musters)
    totals = {}
    for row in PwpDailyAttendance.objects.filter(muster__in=musters, present=True).values(
            "enrollment_id", "muster_id", "muster__daily_wage").annotate(days=Count("id")):
        entry = totals.setdefault(row["enrollment_id"], {"days": 0, "amount": Decimal(0), "regions": set(), "paas": {}})
        entry["days"] += row["days"]
        entry["amount"] += row["days"] * row["muster__daily_wage"]
        entry["regions"].add(regions[str(row["muster_id"])])
        paa_id = paas[str(row["muster_id"])].pk
        entry["paas"][paa_id] = entry["paas"].get(paa_id, Decimal(0)) + row["days"] * row["muster__daily_wage"]
    from . import cmc_lsp
    staff = cmc_lsp.staff_payments(musters)
    if not totals and not staff:
        raise ValidationError(f"The {label} muster rolls have no present days to pay.")

    plan = PaymentPlan.objects.filter(pk=data.get("payment_plan_id"), is_deleted=False,
                                      benefit_plan_id=str(programme.benefit_plan_id),
                                      benefit_plan_type=ContentType.objects.get_for_model(BenefitPlan)).first()
    if plan is None:
        raise ValidationError("Choose a payment plan of this programme's benefit plan.")
    cycle = PaymentCycle.objects.filter(pk=data.get("payment_cycle_id"), is_deleted=False, status="ACTIVE").first()
    if cycle is None:
        raise ValidationError("Choose an active payment cycle.")
    dates = list(PwpDailyAttendance.objects.filter(muster__in=musters, present=True).values_list("work_date", flat=True))
    dates += list(PwpStaffAttendance.objects.filter(muster__in=musters, present=True).values_list("work_date", flat=True))
    if not cycle.start_date <= min(dates) <= max(dates) <= cycle.end_date:
        raise ValidationError("The payment cycle must cover every paid work date of the month.")
    method = data.get("payment_method")
    if not method or not PaymentMethodStorage.get_chosen_payment_method(method):
        raise ValidationError("Select a configured payroll payment method.")
    point = None
    if data.get("payment_point_id"):
        point = scoped(PaymentPoint.objects.filter(is_deleted=False), user).get(pk=data["payment_point_id"])

    payroll = Payroll(name=f"PWP {programme.code} {label}", payment_plan=plan, payment_cycle=cycle,
                      payment_method=method, payment_point=point)
    payroll.save(user=user)
    due = datetime.date(year, month, calendar.monthrange(year, month)[1])
    line_paas = []
    for enrollment in PwpHousehold.objects.filter(pk__in=list(totals)).select_related("household"):
        members = GroupIndividual.objects.filter(group_id=enrollment.household_id, is_deleted=False,
                                                 individual__is_deleted=False)
        recipient = members.filter(recipient_type="PRIMARY").first() or members.filter(role="HEAD").first()
        if not recipient:
            raise ValidationError(f"Household {enrollment.household.code} has no primary recipient or head to pay.")
        total = totals[enrollment.pk]
        benefit = BenefitConsumption(individual_id=recipient.individual_id, code=f"PWP-{payroll.pk}-{enrollment.pk}",
                                     date_due=due, amount=total["amount"], type="PWP",
                                     json_ext={"pwp_household_id": str(enrollment.pk), "days_worked": total["days"],
                                               "payee_type": "BENEFICIARY",
                                               "pwp_muster_ids": [str(muster.pk) for muster in musters],
                                               "region": ", ".join(sorted(filter(None, total["regions"]))),
                                               "period": f"{year}-{month:02d}",
                                               **payments.line_paa_fields(total["paas"])})
        benefit.save(user=user)
        PayrollBenefitConsumption(payroll=payroll, benefit=benefit).save(user=user)
        line_paas.append(total["paas"])
    breakdown = {"BENEFICIARY": {"payees": len(totals), "days": sum(total["days"] for total in totals.values()),
                                 "amount": str(sum((total["amount"] for total in totals.values()), Decimal(0)))}}
    # CMC members and LSPs are paid as themselves, at the muster rolls' CMC / LSP daily rates (SRS FR 3.1.13)
    for (kind, individual_id), total in sorted(staff.items(), key=lambda item: (item[0][0], str(item[0][1]))):
        # a committee member or provider is paid from the PAA of their (first) subproject
        staff_paas = {paas[str(total["musters"][0])].pk: total["amount"]}
        benefit = BenefitConsumption(individual_id=individual_id, code=f"PWP-{payroll.pk}-{kind}-{individual_id}"[:255],
                                     date_due=due, amount=total["amount"], type="PWP",
                                     json_ext={"payee_type": kind, "days_worked": total["days"],
                                               "pwp_muster_ids": total["musters"],
                                               "region": ", ".join(sorted(filter(None, {regions.get(muster_id) for muster_id in total["musters"]}))),
                                               "period": f"{year}-{month:02d}",
                                               **payments.line_paa_fields(staff_paas)})
        benefit.save(user=user)
        PayrollBenefitConsumption(payroll=payroll, benefit=benefit).save(user=user)
        line_paas.append(staff_paas)
        entry = breakdown.setdefault(kind, {"payees": 0, "days": 0, "amount": "0"})
        entry["payees"] += 1
        entry["days"] += total["days"]
        entry["amount"] = str(Decimal(entry["amount"]) + total["amount"])
    PwpMuster.objects.filter(pk__in=[muster.pk for muster in musters]).update(payroll=payroll)
    batch = PwpPayrollBatch.objects.create(
        created_by=user, programme=programme, year=year, month=month, payroll=payroll,
        households=len(totals), present_days=sum(total["days"] for total in totals.values()),
        amount=sum((Decimal(entry["amount"]) for entry in breakdown.values()), Decimal(0)), breakdown=breakdown)
    # each PAA reviews its share before the payroll goes on (FR 3.1.14); acceptance comes after the electronic
    # payment lists are approved (payments.after_review)
    payments.start_reviews(user, batch, line_paas)
    comment = f"{payroll.name}: {batch.households} households, {batch.present_days} days, TZS {batch.amount}"
    event(user, batch, "generate_payroll", comment=comment)
    for muster in musters:
        event(user, muster, "generate_payroll", muster.status, comment)
    return {"id": str(batch.pk), "payroll_id": str(payroll.pk), "households": batch.households,
            "present_days": batch.present_days, "amount": str(batch.amount), "breakdown": breakdown}


OPEN_CHANGE = (PwpParticipantChange.IN_REVIEW,)


def _name(person):
    return f"{person.first_name} {person.last_name}"


def household_stand_ins(spd, participant_list, enrollment, day):
    """Members of the household who could take a leaving member's place on `day`: not on the list, able to work,
    not on another subproject then."""
    members = [membership.individual for membership in GroupIndividual.objects.filter(
        group_id=enrollment.household_id, is_deleted=False, individual__is_deleted=False).select_related("individual")
        .exclude(individual_id__in=participant_list.participants.values("individual_id"))]
    busy = busy_elsewhere(spd, [person.pk for person in members])
    return [person for person in members if can_work(person, day) and person.pk not in busy]


def _last_worked(spd, person):
    return PwpDailyAttendance.objects.filter(muster__spd=spd, worker=person, present=True).aggregate(
        last=Max("work_date"))["last"]


def raise_participant_change(user, data):
    """A participant leaves an approved list, optionally replaced. Nothing changes until PAA and TMU approve."""
    spd = scoped(PwpSpd.objects.all(), user).get(pk=data["spd_id"])
    participant_list = PwpParticipantList.objects.select_for_update().get(spd=spd)
    if participant_list.status != PwpParticipantList.APPROVED:
        raise ValidationError("Changes are raised on an approved participant list; correct the draft list instead.")
    participant = participant_list.participants.select_related("individual", "enrollment__household").get(
        individual_id=data["participant_id"])
    name = _name(participant.individual)
    if participant.exited_on:
        raise ValidationError(f"{name} already left this subproject.")
    if participant.changes.filter(status__in=OPEN_CHANGE).exists():
        raise ValidationError(f"A change for {name} is already awaiting review.")
    reason = str(data.get("reason") or "")
    if reason not in PwpParticipantChange.REASONS:
        raise ValidationError("Choose why the participant leaves.")
    effective = date(data["effective_date"])
    if not spd.start_date <= effective <= spd.end_date:
        raise ValidationError("The change must take effect within the subproject's dates.")
    if participant.joined_on and effective <= participant.joined_on:
        raise ValidationError(f"{name} only joined on {participant.joined_on:%d %b %Y}.")
    last = _last_worked(spd, participant.individual)
    if last and effective <= last:
        raise ValidationError(f"{name} was marked present on {last:%d %b %Y}; the change must take effect after that.")
    replacement, replacement_enrollment = None, None
    if data.get("replacement_id"):
        membership = GroupIndividual.objects.filter(
            individual_id=data["replacement_id"], is_deleted=False, individual__is_deleted=False,
            group_id__in=spd_households(spd).values("household_id")).select_related("individual").first()
        if membership is None:
            raise ValidationError("The replacement must be a member of a programme household at this subproject's location.")
        replacement = membership.individual
        if participant_list.participants.filter(individual=replacement).exists():
            raise ValidationError(f"{_name(replacement)} is already on this participant list.")
        if not can_work(replacement, effective):
            raise ValidationError(f"{_name(replacement)} must be aged 18-65 on the effective date with no recorded disability.")
        busy = busy_elsewhere(spd, [replacement.pk])
        if busy:
            raise ValidationError(f"{_name(replacement)} already works on {busy[replacement.pk]} in the same period.")
        replacement_enrollment = spd_households(spd).get(household_id=membership.group_id)
        if replacement_enrollment.pk != participant.enrollment_id:
            same = household_stand_ins(spd, participant_list, participant.enrollment, effective)
            if same:
                raise ValidationError(f"Replace {name} from the same household first: "
                                      f"{', '.join(_name(person) for person in same)} can work.")
    change = PwpParticipantChange.objects.create(
        created_by=user, participant_list=participant_list, participant=participant, reason=reason,
        effective_date=effective, replacement=replacement, replacement_enrollment=replacement_enrollment,
        note=str(data.get("note") or "").strip())
    approvals.start_review(user, change)
    change.save(update_fields=["status", "approval_request", "updated_at"])
    event(user, change, "raise_participant_change", comment=change.note or reason)
    return {"id": str(change.pk), "status": change.status}


def decide_participant_change(user, action, data):
    change = PwpParticipantChange.objects.select_for_update(of=("self",)).select_related(
        "participant__individual", "participant_list__spd", "replacement").get(pk=data["id"])
    scoped(PwpSpd.objects.all(), user).get(pk=change.participant_list.spd_id)
    previous = change.status
    if action != "withdraw_participant_change":
        change = approvals.decide(user, change, data.get("decision"), data.get("comment"),
                                  before_final=lambda: check_change_applies(change))
        return {"id": str(change.pk), "status": change.status}
    if previous not in OPEN_CHANGE:
        raise ValidationError("This change is no longer awaiting review.")
    if change.created_by_id != user.pk:
        raise ValidationError("Only the user who raised a change can withdraw it.")
    approvals.cancel_open(user, change)
    change.status = PwpParticipantChange.WITHDRAWN
    change.save()
    event(user, change, action, previous, data.get("comment", ""))
    return {"id": str(change.pk), "status": change.status}


def check_change_applies(change):
    """Before the last approval: the change can still take effect."""
    spd, participant = change.participant_list.spd, change.participant
    last = _last_worked(spd, participant.individual)
    if last and change.effective_date <= last:
        raise ValidationError(f"{_name(participant.individual)} was marked present on {last:%d %b %Y}, on or after the "
                              f"effective date. Return the change so it can be raised with a later date.")
    if change.replacement_id:
        if change.participant_list.participants.filter(individual_id=change.replacement_id).exists():
            raise ValidationError(f"{_name(change.replacement)} is already on this participant list.")
        busy = busy_elsewhere(spd, [change.replacement_id])
        if busy:
            raise ValidationError(f"{_name(change.replacement)} now works on {busy[change.replacement_id]}.")


def apply_participant_change(change):
    """Approved: the member stops on the effective date and the replacement, if any, starts on it."""
    check_change_applies(change)
    spd, participant = change.participant_list.spd, change.participant
    participant.exited_on, participant.exit_reason = change.effective_date, change.reason
    participant.save(update_fields=["exited_on", "exit_reason", "updated_at"])
    if change.replacement_id:
        PwpParticipant.objects.create(created_by=change.created_by, participant_list=change.participant_list,
                                      enrollment=change.replacement_enrollment, individual=change.replacement,
                                      joined_on=change.effective_date)


def month_start(value):
    """The first day of a month given as YYYY-MM or a date."""
    text = str(value or "").strip()
    try:
        year, month = (int(part) for part in text.split("-")[:2])
        return datetime.date(year, month, 1)
    except (ValueError, TypeError):
        raise ValidationError("Choose the month the rate starts (YYYY-MM).")


def rate_for(programme_id, year, month):
    """The daily wage in force for a month: the latest rate starting on or before it, or else the programme's
    current rate (programmes set up before rates had dates)."""
    rate = PwpWageRate.objects.filter(programme_id=programme_id, effective_from__lte=datetime.date(year, month, 1)).order_by(
        "-effective_from").first()
    if rate is not None:
        return rate.daily_wage
    if PwpWageRate.objects.filter(programme_id=programme_id).exists():
        return None  # rates start after this month
    current = PwpWageSettings.objects.filter(programme_id=programme_id).first()
    return current.daily_wage if current else None


def _sync_current_wage(user, programme):
    """Keep PwpWageSettings (read by older screens) on the rate in force this month."""
    day = today()
    wage = rate_for(programme.pk, day.year, day.month)
    current = PwpWageSettings.objects.filter(programme=programme).first()
    if wage is None:
        return
    if current is None:
        PwpWageSettings.objects.create(programme=programme, created_by=user, daily_wage=wage)
    elif current.daily_wage != wage:
        current.daily_wage = wage
        current.save()


def save_wage_rate(user, data):
    """A daily wage from a month on (this month when none is given). Muster rolls already created keep the rate they
    took; new ones take the rate in force for their own month."""
    programme = programme_for(user, data["programme_id"], lock=True)
    wage = number(data["daily_wage"], "Daily wage", Decimal("0.01"))
    start = month_start(data.get("effective_from") or today().strftime("%Y-%m"))
    if not PwpWageRate.objects.filter(programme=programme).exists():
        # the first dated rate: whatever was in force so far becomes the rate from the programme's start
        current = PwpWageSettings.objects.filter(programme=programme).first()
        opening = programme.start_date.replace(day=1)
        if current is not None and start > opening:
            PwpWageRate.objects.create(programme=programme, created_by=user, effective_from=opening,
                                       daily_wage=current.daily_wage)
    rate = PwpWageRate.objects.filter(programme=programme, effective_from=start).first()
    before = str(rate.daily_wage) if rate else None
    if rate is None:
        rate = PwpWageRate(programme=programme, created_by=user, effective_from=start)
    rate.daily_wage = wage
    rate.full_clean()
    rate.save()
    _sync_current_wage(user, programme)
    event(user, programme, "update_wage_settings",
          comment=json.dumps({"from": start.isoformat(), "before": before, "after": str(wage)}))
    return {"id": str(rate.pk), "programme_id": str(programme.pk)}


def delete_wage_rate(user, data):
    """Only a rate that has not started yet can be removed; past rates are history."""
    rate = PwpWageRate.objects.select_for_update().select_related("programme").get(pk=data["id"])
    programme_for(user, rate.programme_id, lock=True)
    if rate.effective_from <= today():
        raise ValidationError("A rate already in force stays in the history. Add a new rate from a later month instead.")
    rate.delete()
    _sync_current_wage(user, rate.programme)
    event(user, rate.programme, "delete_wage_rate", comment=f"{rate.effective_from:%B %Y}: {rate.daily_wage}")
    return {"id": str(data["id"]), "deleted": True}


def programme_months_action(user, action, data):
    if action == "generate_programme_months":
        programme = programme_for(user, data["programme_id"], lock=True)
        taken = set(programme.programme_months.values_list("year", "month"))
        number_ = (programme.programme_months.aggregate(n=Max("number"))["n"] or 0)
        day, created = programme.start_date.replace(day=1), 0
        while day <= programme.end_date:
            if (day.year, day.month) not in taken:
                number_ += 1
                PwpProgrammeMonth.objects.create(created_by=user, programme=programme, number=number_, year=day.year,
                                                 month=day.month)
                created += 1
            day = (day + datetime.timedelta(days=32)).replace(day=1)
        event(user, programme, action, comment=f"{created} months added")
        return {"programme_id": str(programme.pk), "created": created}
    if action == "delete_programme_month":
        month = PwpProgrammeMonth.objects.select_for_update().get(pk=data["id"])
        programme_for(user, month.programme_id, lock=True)
        if month.musters.exists():
            raise ValidationError(f"Month {month.number} has muster rolls. Deactivate it instead of deleting it.")
        month.delete()
        return {"id": str(data["id"]), "deleted": True}
    programme = programme_for(user, data["programme_id"], lock=True)
    month = PwpProgrammeMonth.objects.select_for_update().get(pk=data["id"], programme=programme) if data.get("id") \
        else PwpProgrammeMonth(created_by=user, programme=programme)
    number_ = int(data["number"])
    year, calendar_month = (int(part) for part in str(data["period"]).split("-")[:2])
    if not 1 <= number_ <= 120 or not 2020 <= year <= 2100 or not 1 <= calendar_month <= 12:
        raise ValidationError("Choose a month number from 1 to 120 and a calendar month.")
    if month.pk and month.musters.exists() and (month.year, month.month) != (year, calendar_month):
        raise ValidationError(f"Month {month.number} has muster rolls, so its calendar month cannot change.")
    others = PwpProgrammeMonth.objects.filter(programme=programme).exclude(pk=month.pk)
    if others.filter(number=number_).exists():
        raise ValidationError(f"The programme already has a Month {number_}.")
    if others.filter(year=year, month=calendar_month).exists():
        raise ValidationError(f"{datetime.date(year, calendar_month, 1):%B %Y} is already a programme month.")
    month.number, month.year, month.month = number_, year, calendar_month
    month.is_active = bool(data.get("is_active", True))
    month.full_clean()
    month.save()
    event(user, programme, action, comment=f"Month {month.number}: {datetime.date(year, calendar_month, 1):%B %Y}"
                                            f"{'' if month.is_active else ' (inactive)'}")
    return {"id": str(month.pk), "programme_id": str(programme.pk)}
