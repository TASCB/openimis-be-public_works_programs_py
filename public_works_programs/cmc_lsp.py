"""Community Management Committees (CMCs) and Local Service Providers (LSPs) of CS-PW subprojects.

SRS FR 3.1.5 and 3.1.9-3.1.13: CMCs and LSPs are registered and listed, their attendance is recorded on the
subproject's muster roll beside the beneficiaries' (and reviewed with it), and they are paid in the regional payroll.

* A CMC belongs to one approved subproject and is approved through the PWP_CMC_APPROVAL flow; only the active members
  of an approved CMC are recorded on muster rolls.
* An LSP is registered for a PAA (district) and assigned to subprojects in it. An LSP linked to a user account may
  record attendance only on the subprojects they are assigned to (right 215014).
* CMC members and LSPs are paid per present day at the programme's dated CMC / LSP daily rate (PwpStaffRate); a
  muster roll keeps the rates in force for its month.
"""
import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q

from . import approvals
from .apps import PublicWorksProgramsConfig as Config
from .workflow_models import (PwpCmc, PwpCmcMember, PwpLsp, PwpLspAssignment, PwpSpd, PwpStaffAttendance,
                              PwpStaffRate, PwpMuster, PwpProgramme)

CMC = "gql_pwp_cmc_register_perms"
LSP = "gql_pwp_lsp_register_perms"
REVIEW = "gql_pwp_cmc_search_perms"  # who signs each review step is the approval flow's business
SETTINGS = "gql_pwp_settings_manage_perms"

ACTIONS = {
    "save_cmc": CMC, "submit_cmc": CMC, "reopen_cmc": CMC,
    "review_cmc": REVIEW, "paa_cmc": REVIEW, "tmu_cmc": REVIEW,
    "save_lsp": LSP, "deactivate_lsp": LSP, "assign_lsp": LSP, "end_lsp_assignment": LSP,
    "save_staff_rate": SETTINGS, "delete_staff_rate": SETTINGS,
}


def execute(user, action, data):
    from .workflow import event
    if action == "save_cmc":
        return save_cmc(user, data)
    if action in ("submit_cmc", "reopen_cmc", "review_cmc", "paa_cmc", "tmu_cmc"):
        cmc = _cmc_for(user, data["id"], lock=True)
        previous = cmc.status
        if action == "submit_cmc":
            if cmc.status not in PwpCmc.EDITABLE:
                raise ValidationError("Only a draft or returned committee can be sent for review.")
            if not cmc.members.filter(is_active=True).exists():
                raise ValidationError("Add the committee's members before sending it for review.")
            if not cmc.members.filter(is_active=True, position=PwpCmcMember.CHAIR).exists():
                raise ValidationError("Name the committee's chair before sending it for review.")
            approvals.start_review(user, cmc)
            cmc.save()
        elif action == "reopen_cmc":
            if cmc.status != PwpCmc.APPROVED:
                raise ValidationError("Only an approved committee can be reopened for changes.")
            if _open_musters(cmc.spd).filter(staff_attendance__kind=PwpStaffAttendance.CMC).exists():
                raise ValidationError("A muster roll in progress already records this committee. Submit or approve it "
                                      "before changing the committee.")
            cmc.status = PwpCmc.DRAFT
            cmc.save()
        else:
            cmc = approvals.decide(user, cmc, data.get("decision"), data.get("comment"))
            return {"id": str(cmc.pk), "status": cmc.status}
        event(user, cmc, action, previous, data.get("comment", ""))
        return {"id": str(cmc.pk), "status": cmc.status}
    if action == "save_lsp":
        return save_lsp(user, data)
    if action == "deactivate_lsp":
        lsp = _lsp_for(user, data["id"], lock=True)
        if lsp.is_active:
            day = _date(data.get("end_date")) or _today()
            lsp.assignments.filter(Q(end_date__isnull=True) | Q(end_date__gt=day)).update(end_date=day)
            lsp.is_active = False
            lsp.save()
            event(user, lsp, action, "ACTIVE", f"Inactive from {day}")
        return {"id": str(lsp.pk), "is_active": lsp.is_active}
    if action == "assign_lsp":
        return assign_lsp(user, data)
    if action == "end_lsp_assignment":
        assignment = PwpLspAssignment.objects.select_for_update().select_related("lsp", "spd").get(pk=data["id"])
        _lsp_for(user, assignment.lsp_id)
        end = _date(data.get("end_date")) or _today()
        if end < assignment.start_date:
            raise ValidationError("The assignment cannot end before it starts.")
        assignment.end_date = end
        assignment.save()
        event(user, assignment, action, comment=f"{_name(assignment.lsp.individual)} leaves {assignment.spd.name} after {end}")
        return {"id": str(assignment.pk), "end_date": str(end)}
    if action == "save_staff_rate":
        return save_staff_rate(user, data)
    if action == "delete_staff_rate":
        rate = PwpStaffRate.objects.select_for_update().get(pk=data["id"])
        from .workflow import programme_for
        programme_for(user, rate.programme_id, lock=True)
        month = rate.effective_from
        field = "cmc_daily_wage" if rate.kind == PwpStaffRate.CMC else "lsp_daily_wage"
        if PwpMuster.objects.filter(spd__programme_id=rate.programme_id, **{field: rate.daily_rate}).filter(
                Q(year__gt=month.year) | Q(year=month.year, month__gte=month.month)).exists():
            raise ValidationError("Muster rolls already use this rate, so it cannot be deleted. Add a new rate instead.")
        event(user, rate.programme, action, comment=f"{rate.kind} rate {rate.daily_rate} from {month:%Y-%m} deleted")
        rate.delete()
        return {"id": str(data["id"]), "deleted": True}
    raise ValidationError("Unknown CMC/LSP action.")


# --- helpers ---------------------------------------------------------------------------------------------------

def _today():
    from .workflow import today
    return today()


def _date(value):
    if value in (None, ""):
        return None
    from .workflow import date
    return date(value)


def _name(person):
    return f"{person.first_name} {person.last_name}"


def _spd_for(user, spd_id, lock=False):
    from .workflow import scoped
    query = PwpSpd.objects.select_related("programme", "location")
    if lock:
        query = query.select_for_update(of=("self",))
    return scoped(query, user).get(pk=spd_id)


def _cmc_for(user, cmc_id, lock=False):
    from .workflow import scoped
    query = PwpCmc.objects.select_related("spd__programme", "spd__location")
    if lock:
        query = query.select_for_update(of=("self",))
    return scoped(query, user, "spd__location").get(pk=cmc_id)


def _lsp_for(user, lsp_id, lock=False):
    from .workflow import scoped
    query = PwpLsp.objects.select_related("individual", "location")
    if lock:
        query = query.select_for_update(of=("self",))
    return scoped(query, user).get(pk=lsp_id)


def _open_musters(spd):
    return PwpMuster.objects.filter(spd=spd, status__in=("DRAFT", "RETURNED", "IN_REVIEW"))


def person_for(user, data, label):
    """An existing registry individual (`individual_id`) or a new one from first/last name, date of birth and sex."""
    from individual.models import Individual
    if data.get("individual_id"):
        return Individual.objects.get(pk=data["individual_id"], is_deleted=False)
    first, last = str(data.get("first_name") or "").strip(), str(data.get("last_name") or "").strip()
    dob = _date(data.get("dob"))
    gender = str(data.get("gender") or "").strip().upper()
    if not first or not last or dob is None:
        raise ValidationError(f"Give the {label}'s first name, last name and date of birth, or pick them from the registry.")
    if gender not in ("M", "F", "MALE", "FEMALE"):
        raise ValidationError(f"Give the {label}'s sex.")
    if dob > _today():
        raise ValidationError(f"The {label}'s date of birth cannot be in the future.")
    person = Individual(first_name=first, last_name=last, dob=dob,
                        json_ext={"gender": "M" if gender.startswith("M") else "F", "pwp_role": label})
    person.save(user=user)
    return person


def staff_rate_for(programme_id, kind, year, month):
    rate = PwpStaffRate.objects.filter(programme_id=programme_id, kind=kind,
                                       effective_from__lte=datetime.date(year, month, 1)).order_by("-effective_from").first()
    return rate.daily_rate if rate else None


# --- CMC ------------------------------------------------------------------------------------------------------

def save_cmc(user, data):
    """Create or update a subproject's committee and its members (full list each time)."""
    from .workflow import event
    if data.get("id"):
        cmc = _cmc_for(user, data["id"], lock=True)
        created = False
    else:
        spd = _spd_for(user, data["spd_id"], lock=True)
        if spd.status != "APPROVED":
            raise ValidationError("Register a committee once the subproject is approved.")
        cmc = PwpCmc.objects.select_for_update().filter(spd=spd).first()
        created = cmc is None
        if created:
            cmc = PwpCmc(spd=spd, created_by=user)
    if cmc.status not in PwpCmc.EDITABLE:
        raise ValidationError("This committee is in review or approved. Reopen an approved committee to change it.")
    name = str(data.get("name") or "").strip() or f"{cmc.spd.name} CMC"
    cmc.name = name[:255]
    if "formed_on" in data:
        cmc.formed_on = _date(data.get("formed_on"))
        if cmc.formed_on and cmc.formed_on > _today():
            raise ValidationError("The committee's formation date cannot be in the future.")
    cmc.full_clean(exclude=["spd", "created_by"])
    cmc.save()
    members = data.get("members")
    if members is not None:
        _save_members(user, cmc, members)
    event(user, cmc, "save_cmc", "" if created else cmc.status, f"{cmc.members.filter(is_active=True).count()} members")
    return {"id": str(cmc.pk), "status": cmc.status}


def _save_members(user, cmc, members):
    if not isinstance(members, list) or len(members) > 50:
        raise ValidationError("Give the committee's members as a list of at most 50.")
    chosen, positions = [], {}
    for entry in members:
        position = str(entry.get("position") or PwpCmcMember.MEMBER).upper()
        if position not in PwpCmcMember.POSITIONS:
            raise ValidationError(f"Unknown committee position {position}.")
        if position in PwpCmcMember.SINGLE:
            if position in positions:
                raise ValidationError(f"The committee can have only one {position.lower()}.")
            positions[position] = True
        chosen.append((entry, position))
    people = []
    for entry, position in chosen:
        person = person_for(user, entry, "committee member")
        if any(person.pk == other.pk for other, _, _ in people):
            raise ValidationError(f"{_name(person)} is listed twice.")
        elsewhere = PwpCmcMember.objects.filter(individual=person, is_active=True,
                                                cmc__spd__end_date__gte=cmc.spd.start_date,
                                                cmc__spd__start_date__lte=cmc.spd.end_date).exclude(cmc=cmc)
        if elsewhere.exists():
            raise ValidationError(f"{_name(person)} already sits on the committee of another subproject running at "
                                  f"the same time.")
        people.append((person, position, str(entry.get("phone") or "").strip()[:32]))
    existing = {member.individual_id: member for member in cmc.members.select_for_update()}
    # the whole list is replaced: step everyone down first so positions can move between members
    cmc.members.filter(is_active=True).update(is_active=False)
    for person, position, phone in people:
        member = existing.get(person.pk) or PwpCmcMember(cmc=cmc, individual=person, created_by=user)
        member.position, member.phone, member.is_active = position, phone, True
        member.save()


# --- LSP ------------------------------------------------------------------------------------------------------

def save_lsp(user, data):
    from location.models import Location
    from .workflow import event, scoped
    from core.models import User
    if data.get("id"):
        lsp = _lsp_for(user, data["id"], lock=True)
        if not lsp.is_active:
            raise ValidationError("This LSP is inactive. Register them again to bring them back.")
        created = False
    else:
        lsp = PwpLsp(created_by=user, individual=person_for(user, data, "LSP"))
        created = True
    if data.get("location_id") not in (None, "") or created:
        location = scoped(Location.objects.filter(validity_to__isnull=True), user, "pk").get(pk=data["location_id"])
        if location.type not in ("D", "W", "V"):
            raise ValidationError("Register the LSP for a PAA (district) or a place in it.")
        while location.type != "D" and location.parent_id:
            location = location.parent
        lsp.location = location
    phone = str(data.get("phone", lsp.phone) or "").strip()
    if not phone:
        raise ValidationError("Give the LSP's phone number.")
    lsp.phone = phone[:32]
    lsp.nin = str(data.get("nin", lsp.nin) or "").strip()[:32]
    lsp.skill = str(data.get("skill", lsp.skill) or "").strip()[:255]
    if "user_id" in data:
        lsp.user = User.objects.get(pk=data["user_id"]) if data.get("user_id") not in (None, "") else None
    clashes = PwpLsp.objects.filter(is_active=True).exclude(pk=lsp.pk)
    if clashes.filter(individual_id=lsp.individual_id).exists():
        raise ValidationError(f"{_name(lsp.individual)} is already registered as an LSP.")
    if lsp.nin and clashes.filter(nin=lsp.nin).exists():
        raise ValidationError(f"NIN {lsp.nin} is already registered for another LSP.")
    if clashes.filter(phone=lsp.phone).exists():
        raise ValidationError(f"Phone {lsp.phone} is already registered for another LSP.")
    if lsp.user_id and clashes.filter(user_id=lsp.user_id).exists():
        raise ValidationError("That user account is already linked to another LSP.")
    lsp.save()
    event(user, lsp, "save_lsp", "" if created else "ACTIVE", "Registered" if created else "Updated")
    return {"id": str(lsp.pk), "is_active": lsp.is_active}


def assign_lsp(user, data):
    from .workflow import event, within
    lsp = _lsp_for(user, data["lsp_id"], lock=True)
    spd = _spd_for(user, data["spd_id"], lock=True)
    if not lsp.is_active:
        raise ValidationError("Only an active LSP can be assigned.")
    if spd.status != "APPROVED":
        raise ValidationError("Assign LSPs to an approved subproject.")
    if not within(spd.location, lsp.location_id):
        raise ValidationError("The subproject is outside the LSP's PAA.")
    start = _date(data.get("start_date")) or spd.start_date
    end = _date(data.get("end_date"))
    if end and end < start:
        raise ValidationError("The assignment cannot end before it starts.")
    if not spd.start_date <= start <= spd.end_date:
        raise ValidationError("The assignment must start within the subproject's dates.")
    assignment, created = PwpLspAssignment.objects.get_or_create(
        lsp=lsp, spd=spd, defaults={"created_by": user, "start_date": start, "end_date": end})
    if not created:
        assignment.start_date, assignment.end_date = start, end
        assignment.save()
    event(user, assignment, "assign_lsp", comment=f"{_name(lsp.individual)} assigned to {spd.name} from {start}")
    return {"id": str(assignment.pk)}


def lsp_of(user):
    """The active LSP linked to this user account, if any."""
    if not getattr(user, "pk", None):
        return None
    return PwpLsp.objects.filter(user_id=user.pk, is_active=True).first()


def require_attendance_capture(user, muster):
    """Clerks with the capture right record any muster roll in their area; an LSP only those of their subprojects."""
    if user.has_perms(Config.gql_pwp_capture_perms):
        return None
    lsp = lsp_of(user)
    if lsp is None or not user.has_perms(Config.gql_pwp_lsp_capture_perms):
        raise PermissionDenied("You do not have permission for this PWP operation.")
    if not lsp.assignments.filter(spd_id=muster.spd_id).exists():
        raise PermissionDenied("You are not assigned to this subproject, so you cannot record its attendance.")
    return lsp


# --- rates ----------------------------------------------------------------------------------------------------

def save_staff_rate(user, data):
    from decimal import Decimal
    from .workflow import event, month_start, number, programme_for
    programme = programme_for(user, data["programme_id"], lock=True)
    kind = str(data.get("kind") or "").upper()
    if kind not in PwpStaffRate.KINDS:
        raise ValidationError("Choose CMC or LSP.")
    start = month_start(data.get("effective_from"))
    rate = number(data["daily_rate"], "Daily rate", Decimal("0.01"))
    month = PwpMuster.objects.filter(spd__programme=programme, year=start.year, month=start.month).exclude(
        status__in=("DRAFT", "RETURNED")).exists()
    if month:
        raise ValidationError(f"Muster rolls of {start:%B %Y} are already submitted. Set the new rate from a later month.")
    obj, created = PwpStaffRate.objects.get_or_create(programme=programme, kind=kind, effective_from=start,
                                                      defaults={"created_by": user, "daily_rate": rate})
    before = None if created else str(obj.daily_rate)
    obj.daily_rate = rate
    obj.save()
    field = "cmc_daily_wage" if kind == PwpStaffRate.CMC else "lsp_daily_wage"
    # draft muster rolls of the month and later take the new rate
    for muster in PwpMuster.objects.filter(spd__programme=programme, status__in=("DRAFT", "RETURNED")).filter(
            Q(year__gt=start.year) | Q(year=start.year, month__gte=start.month)):
        setattr(muster, field, staff_rate_for(programme.pk, kind, muster.year, muster.month))
        muster.save(update_fields=[field, "updated_at"])
    event(user, programme, "save_staff_rate", comment=f"{kind} rate from {start:%Y-%m}: {before} -> {rate}")
    return {"id": str(obj.pk), "programme_id": str(programme.pk)}


# --- attendance -----------------------------------------------------------------------------------------------

def listed_staff(spd, on_date):
    """{individual id: (kind, cmc member or None, lsp or None)} expected on a muster day: the active members of the
    approved CMC and the LSPs assigned that day."""
    staff = {}
    cmc = PwpCmc.objects.filter(spd=spd, status=PwpCmc.APPROVED).first()
    if cmc:
        for member in cmc.members.filter(is_active=True).select_related("individual"):
            staff[member.individual_id] = (PwpStaffAttendance.CMC, member, None)
    for assignment in PwpLspAssignment.objects.filter(spd=spd, lsp__is_active=True).select_related("lsp__individual"):
        if assignment.active_on(on_date) and assignment.lsp.individual_id not in staff:
            staff[assignment.lsp.individual_id] = (PwpStaffAttendance.LSP, None, assignment.lsp)
    return staff


def save_staff_day(user, muster, work_date, entries, complete):
    """Record CMC members' and LSPs' attendance for one muster day (called by workflow.save_day)."""
    if not isinstance(entries, list) or len(entries) > 200:
        raise ValidationError("Provide the committee's and LSPs' attendance as a list.")
    expected = listed_staff(muster.spd, work_date)
    rows, seen = [], set()
    for entry in entries:
        from uuid import UUID
        individual_id = UUID(str(entry["individual_id"]))
        if individual_id not in expected:
            raise ValidationError("Only members of the approved committee and LSPs assigned that day can be recorded.")
        if individual_id in seen or not isinstance(entry.get("present"), bool):
            raise ValidationError("Provide each committee member and LSP once and mark present or absent.")
        seen.add(individual_id)
        kind, member, lsp = expected[individual_id]
        if entry["present"] and PwpStaffAttendance.objects.filter(
                individual_id=individual_id, work_date=work_date, present=True).exclude(muster=muster).exists():
            raise ValidationError(f"{_name((member or lsp).individual)} is already present at another subproject on "
                                  f"{work_date:%d %b %Y}.")
        remarks = str(entry.get("remarks") or "").strip()
        if len(remarks) > 1000:
            raise ValidationError("Keep remarks to 1,000 characters.")
        rows.append(PwpStaffAttendance(created_by=user, muster=muster, kind=kind, cmc_member=member, lsp=lsp,
                                       individual_id=individual_id, work_date=work_date, present=entry["present"],
                                       remarks=remarks))
    if complete and set(expected) - seen:
        missing = [_name((expected[pk][1] or expected[pk][2]).individual) for pk in set(expected) - seen]
        raise ValidationError(f"Record every committee member and LSP before completing the day: "
                              f"{', '.join(sorted(missing)[:5])}{' and more' if len(missing) > 5 else ''} not recorded yet.")
    return rows


def staff_payments(musters):
    """{(kind, individual id): {"days", "amount"}} for the present days of CMC members and LSPs on these musters."""
    from django.db.models import Count
    totals = {}
    for row in PwpStaffAttendance.objects.filter(muster__in=musters, present=True).values(
            "kind", "individual_id", "muster_id", "muster__cmc_daily_wage", "muster__lsp_daily_wage",
            "muster__spd__name").annotate(days=Count("id")):
        rate = row["muster__cmc_daily_wage"] if row["kind"] == PwpStaffAttendance.CMC else row["muster__lsp_daily_wage"]
        if rate is None:
            raise ValidationError(f"Set the programme's {row['kind']} daily rate before paying the "
                                  f"{row['muster__spd__name']} muster roll.")
        entry = totals.setdefault((row["kind"], row["individual_id"]), {"days": 0, "amount": 0, "musters": []})
        entry["days"] += row["days"]
        entry["amount"] += row["days"] * rate
        entry["musters"].append(str(row["muster_id"]))
    return totals


def programme_rates(programme_id):
    return [{"id": str(rate.pk), "kind": rate.kind, "effective_from": str(rate.effective_from),
             "daily_rate": str(rate.daily_rate)}
            for rate in PwpStaffRate.objects.filter(programme_id=programme_id).order_by("kind", "-effective_from")]


__all__ = ["ACTIONS", "execute", "listed_staff", "save_staff_day", "staff_payments", "staff_rate_for",
           "require_attendance_capture", "lsp_of", "programme_rates", "PwpProgramme"]
