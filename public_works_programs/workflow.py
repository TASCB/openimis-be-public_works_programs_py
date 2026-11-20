"""Transactional PWP operations shared by web and mobile GraphQL clients."""
import calendar
import datetime
import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.utils import timezone
from individual.models import Group, GroupIndividual
from location.models import Location, LocationManager
from .apps import PublicWorksProgramsConfig as Config
from .workflow_models import PwpProgramme, PwpWageSettings, PwpWorkingDaySettings, PwpHousehold, PwpSpd, PwpMuster, PwpDailyAttendance, PwpWorkflowEvent


MAX_REGISTERED_HOUSEHOLDS = 75_000


def require(user, key):
    if not user or not user.is_authenticated or not user.has_perms(getattr(Config, key)):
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


def with_eligible_member(households):
    as_of = today()
    members = GroupIndividual.objects.filter(
        group_id=OuterRef("pk"), is_deleted=False, individual__is_deleted=False,
        individual__dob__gt=years_before(as_of, 66), individual__dob__lte=years_before(as_of, 18),
    )
    return households.filter(Exists(members))


def registration_locations(programme):
    roots = set(programme.registration_districts.values_list("pk", flat=True)) or {programme.location_id}
    locations = set(roots)
    while roots:
        roots = set(Location.objects.filter(parent_id__in=roots, validity_to__isnull=True)
                    .values_list("pk", flat=True)) - locations
        locations.update(roots)
    return locations


def pmt_eligible(score, cutoff):
    """Equality is ineligible: this programme explicitly targets ABOVE cutoff."""
    return number(score, "Household PMT score") > number(cutoff, "PMT cutoff")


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
        "update_working_day_settings": "gql_pwp_settings_manage_perms",
        "create_programme": "gql_pwp_programme_manage_perms",
        "configure_programme": "gql_pwp_programme_manage_perms",
        "update_registration_criteria": "gql_pwp_programme_manage_perms",
        "register_households": "gql_pwp_capture_perms",
        "capture_spd": "gql_pwp_capture_perms", "resubmit_spd": "gql_pwp_capture_perms",
        "create_muster": "gql_pwp_capture_perms", "save_attendance": "gql_pwp_capture_perms",
        "submit_muster": "gql_pwp_capture_perms", "generate_payroll": "gql_pwp_payroll_perms",
        "paa_spd": "gql_pwp_paa_approve_perms", "tmu_spd": "gql_pwp_tmu_approve_perms",
        "paa_muster": "gql_pwp_paa_approve_perms", "tmu_muster": "gql_pwp_tmu_approve_perms",
    }
    if action not in permissions:
        raise ValidationError("Unknown PWP action.")
    require(user, permissions[action])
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
        if action == "update_registration_criteria":
            event(user, obj, action, comment=json.dumps(previous_criteria))
            return {"id": str(obj.pk)}
    elif action == "register_households":
        programme = programme_for(user, data["programme_id"], lock=True)
        ids = {UUID(str(pk)) for pk in data["household_ids"]}
        if not ids or len(ids) > 500:
            raise ValidationError("Select between 1 and 500 households.")
        households = list(Group.get_queryset(Group.objects.select_for_update().filter(pk__in=ids, is_deleted=False), user))
        if len(households) != len(ids):
            raise ValidationError("One or more households are unavailable in your location scope.")
        registered = set(programme.households.filter(household_id__in=ids).values_list("household_id", flat=True))
        new_ids = ids - registered
        if new_ids and programme.households.count() + len(new_ids) > MAX_REGISTERED_HOUSEHOLDS:
            raise ValidationError(f"A programme can register at most {MAX_REGISTERED_HOUSEHOLDS:,} households.")
        allowed_locations = registration_locations(programme)
        households_with_workers = set(with_eligible_member(Group.objects.filter(pk__in=new_ids)).values_list("pk", flat=True))
        from social_protection.models import GroupBeneficiary
        for household in households:
            if household.pk in registered:
                continue
            score = (household.json_ext or {}).get("pmt_score_household")
            if household.location_id not in allowed_locations or not pmt_eligible(score, programme.pmt_cutoff):
                raise ValidationError(f"Household {household.code} must be in the programme area and strictly above its PMT cutoff.")
            if household.pk not in households_with_workers:
                raise ValidationError(f"Household {household.code} must have a member aged 18–65.")
            beneficiary = GroupBeneficiary.objects.filter(group=household, benefit_plan=programme.benefit_plan, is_deleted=False).first()
            if beneficiary and beneficiary.status != "ACTIVE":
                raise ValidationError(f"Household {household.code} has an inactive programme enrolment. Resolve it before registration.")
            if not beneficiary:
                beneficiary = GroupBeneficiary(group=household, benefit_plan=programme.benefit_plan,
                    status="ACTIVE", json_ext={"pwp_programme_id": str(programme.pk), "pmt_score": str(score), "pmt_cutoff": str(programme.pmt_cutoff)})
                beneficiary.save(user=user)
            obj, created = PwpHousehold.objects.get_or_create(programme=programme, household=household,
                defaults={"created_by": user, "beneficiary": beneficiary, "pmt_score": score, "cutoff_used": programme.pmt_cutoff})
            if created:
                event(user, obj, action)
        return {"registered": len(households)}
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
        if not within(location, programme.location_id) or not programme.start_date <= start <= end <= programme.end_date:
            raise ValidationError("SPD location and dates must fall within the programme.")
        if not programme.households.filter(household__location=location).exists():
            raise ValidationError("Register programme households at the SPD location before capturing SPDs.")
        source = data.get("capture_source", "WEB")
        if source not in ("WEB", "MOBILE") or not str(data.get("name", "")).strip() or not str(data.get("sector", "")).strip():
            raise ValidationError("Name, sector and valid capture source are required.")
        details = data.get("details", {})
        if not isinstance(details, dict):
            raise ValidationError("SPD details must be an object.")
        obj = PwpSpd.objects.create(created_by=user, programme=programme, location=location,
            name=data["name"], sector=data["sector"], description=data.get("description", ""),
            start_date=start, end_date=end, budget=number(data["budget"], "Budget"),
            capture_source=source, client_reference=reference, details=details)
    elif action.endswith("_spd"):
        obj = scoped(PwpSpd.objects.select_for_update(), user).get(pk=data["id"])
        previous = obj.status
        if action == "resubmit_spd":
            if previous != "RETURNED":
                raise ValidationError("Only returned SPDs can be resubmitted.")
            # Capture fields may be corrected, but programme and location remain fixed.
            for field in ("name", "sector", "description", "details"):
                if field in data:
                    setattr(obj, field, data[field])
            if not obj.name.strip() or not obj.sector.strip() or not isinstance(obj.details, dict):
                raise ValidationError("Name, sector and valid details are required.")
            if "budget" in data:
                obj.budget = number(data["budget"], "Budget")
            start = date(data.get("start_date", obj.start_date))
            end = date(data.get("end_date", obj.end_date))
            if not obj.programme.start_date <= start <= end <= obj.programme.end_date:
                raise ValidationError("SPD dates must fall within the programme.")
            obj.start_date, obj.end_date = start, end
            obj.status = "PAA_REVIEW"
        else:
            approve(user, obj, action.startswith("paa"), data)
        obj.full_clean()
        obj.save()
        event(user, obj, action, previous, data.get("comment", ""))
        return {"id": str(obj.pk), "status": obj.status}
    elif action == "create_muster":
        spd = scoped(PwpSpd.objects.select_for_update(), user).get(pk=data["spd_id"])
        if spd.status != "APPROVED":
            raise ValidationError("PAA and TMU must approve SPDs before attendance can start.")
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
        wage = PwpWageSettings.objects.filter(programme_id=spd.programme_id).first()
        limits = PwpWorkingDaySettings.objects.filter(programme_id=spd.programme_id).first()
        if wage is None or limits is None:
            raise ValidationError("A PWP settings administrator must configure this programme’s wage rate and working-day limits before muster rolls can be created.")
        days = min(limits.maximum_monthly_days, (min(last, spd.end_date) - max(first, spd.start_date)).days + 1)
        obj, created = PwpMuster.objects.get_or_create(spd=spd, year=year, month=month,
            defaults={"created_by": user, "maximum_days": days, "daily_wage": wage.daily_wage,
                      "maximum_monthly_days": limits.maximum_monthly_days, "maximum_total_days": limits.maximum_total_days})
        if not created:
            return {"id": str(obj.pk), "status": obj.status}
    else:
        obj = scoped(PwpMuster.objects.select_for_update(), user, "spd__location").get(pk=data["id"])
        # Serialize attendance across all worksites in a programme for day/cap checks.
        programme_for(user, obj.spd.programme_id, lock=True)
        previous = obj.status
        if action == "save_attendance":
            if obj.status not in ("DRAFT", "RETURNED") or obj.payroll_id:
                raise ValidationError("Attendance is locked. Return the muster for correction first.")
            day = date(data["work_date"])
            if (day.year, day.month) != (obj.year, obj.month) or day > today() or not obj.spd.start_date <= day <= obj.spd.end_date:
                raise ValidationError("Attendance must be within the muster month and SPD dates, and cannot be in the future.")
            entries = data["entries"]
            if not isinstance(entries, list) or not entries or len(entries) > 500:
                raise ValidationError("Provide between 1 and 500 household attendance entries.")
            seen = set()
            for entry in entries:
                enrollment = PwpHousehold.objects.select_related("household").get(
                    pk=entry["enrollment_id"], programme_id=obj.spd.programme_id,
                    household__location_id=obj.spd.location_id, household__is_deleted=False,
                    beneficiary__is_deleted=False, beneficiary__status="ACTIVE")
                if enrollment.pk in seen or not isinstance(entry.get("present"), bool):
                    raise ValidationError("Provide each household once and mark present or absent.")
                seen.add(enrollment.pk)
                present = entry["present"]
                worker = worker_for(enrollment, entry.get("worker_id"), day) if present else None
                other = PwpDailyAttendance.objects.filter(enrollment=enrollment, present=True).exclude(muster=obj, work_date=day)
                if present:
                    if other.filter(work_date=day).exists():
                        raise ValidationError("This household already worked on this date at another worksite.")
                    if other.count() >= obj.maximum_total_days:
                        raise ValidationError("This household has reached the programme working day limit.")
                    if other.filter(work_date__year=obj.year, work_date__month=obj.month).count() >= obj.maximum_monthly_days:
                        raise ValidationError("This household has reached the monthly working day limit.")
                PwpDailyAttendance.objects.update_or_create(muster=obj, enrollment=enrollment, work_date=day,
                    defaults={"created_by": user, "worker": worker, "present": present})
            if obj.attendance.values("work_date").distinct().count() > obj.maximum_days:
                raise ValidationError("The muster exceeds its configured working days.")
        elif action == "submit_muster":
            if obj.status not in ("DRAFT", "RETURNED") or not obj.attendance.exists():
                raise ValidationError("Capture attendance before submitting a draft or returned muster.")
            obj.status = "PAA_REVIEW"
        elif action in ("paa_muster", "tmu_muster"):
            if obj.payroll_id:
                raise ValidationError("Attendance is already included in payroll.")
            approve(user, obj, action.startswith("paa"), data)
        elif action == "generate_payroll":
            if obj.status != "APPROVED":
                raise ValidationError("PAA and TMU must approve attendance before payroll generation.")
            if obj.payroll_id:
                return {"id": str(obj.pk), "payroll_id": str(obj.payroll_id), "status": obj.status}
            generate_payroll(user, obj, data)
        obj.full_clean()
        obj.save()
        event(user, obj, action, previous, data.get("comment", ""))
        return {"id": str(obj.pk), "status": obj.status, "payroll_id": str(obj.payroll_id) if obj.payroll_id else None}
    obj.full_clean()
    event(user, obj, action)
    return {"id": str(obj.pk), "status": getattr(obj, "status", None)}


def approve(user, obj, paa, data):
    expected = "PAA_REVIEW" if paa else "TMU_REVIEW"
    if obj.status != expected:
        raise ValidationError(f"This record must be in {expected} for this decision.")
    if data.get("decision") not in ("APPROVED", "RETURNED"):
        raise ValidationError("Choose APPROVED or RETURNED.")
    if data["decision"] == "RETURNED":
        if not str(data.get("comment", "")).strip():
            raise ValidationError("Explain the correction required.")
        obj.status = "RETURNED"
        obj.paa_approved_by = obj.tmu_approved_by = None
    else:
        if not paa and obj.paa_approved_by_id == user.pk:
            raise ValidationError("A different TMU officer must perform the second approval.")
        setattr(obj, "paa_approved_by" if paa else "tmu_approved_by", user)
        obj.status = "TMU_REVIEW" if paa else "APPROVED"


def generate_payroll(user, muster, data):
    """Use the existing payroll approval, payment and reconciliation pipeline."""
    from payroll.models import Payroll, PayrollBenefitConsumption, BenefitConsumption
    from payroll.services import PayrollService
    records = list(muster.attendance.filter(present=True).values("enrollment_id").annotate(days=Count("id")))
    if not records:
        raise ValidationError("There are no payable attendance days in this muster.")
    from contribution_plan.models import PaymentPlan
    from payment_cycle.models import PaymentCycle
    from django.contrib.contenttypes.models import ContentType
    from social_protection.models import BenefitPlan
    from payroll.payments_registry import PaymentMethodStorage
    from payroll.models import PaymentPoint
    plan = PaymentPlan.objects.get(pk=data["payment_plan_id"], is_deleted=False,
        benefit_plan_id=str(muster.spd.programme.benefit_plan_id),
        benefit_plan_type=ContentType.objects.get_for_model(BenefitPlan))
    cycle = PaymentCycle.objects.get(pk=data["payment_cycle_id"], is_deleted=False, status="ACTIVE")
    dates = list(muster.attendance.filter(present=True).values_list("work_date", flat=True))
    if not cycle.start_date <= min(dates) <= max(dates) <= cycle.end_date:
        raise ValidationError("The payment cycle must cover all payable work dates.")
    method = data["payment_method"]
    if not PaymentMethodStorage.get_chosen_payment_method(method):
        raise ValidationError("Select a configured payroll payment method.")
    point = None
    if data.get("payment_point_id"):
        point = scoped(PaymentPoint.objects.filter(is_deleted=False), user).get(pk=data["payment_point_id"])
    payroll = Payroll(name=f"PWP {muster.spd.name} {muster.year}-{muster.month:02d}",
        payment_plan=plan, payment_cycle=cycle, payment_method=method, payment_point=point)
    payroll.save(user=user)
    for record in records:
        enrollment = PwpHousehold.objects.get(pk=record["enrollment_id"])
        members = GroupIndividual.objects.filter(group_id=enrollment.household_id,
            is_deleted=False, individual__is_deleted=False).select_related("individual")
        recipient = members.filter(recipient_type="PRIMARY").first() or members.filter(role="HEAD").first()
        if not recipient:
            raise ValidationError("Every payable household must have a primary recipient or household head.")
        benefit = BenefitConsumption(individual_id=recipient.individual_id,
            code=f"PWP-{muster.pk}-{enrollment.pk}",
            date_due=datetime.date(muster.year, muster.month, calendar.monthrange(muster.year, muster.month)[1]),
            amount=Decimal(record["days"]) * muster.daily_wage, type="PWP",
            json_ext={"pwp_muster_id": str(muster.pk), "pwp_household_id": str(enrollment.pk),
                      "days_worked": record["days"], "daily_wage": str(muster.daily_wage)})
        benefit.save(user=user)
        link = PayrollBenefitConsumption(payroll=payroll, benefit=benefit)
        link.save(user=user)
    PayrollService(user).create_accept_payroll_task(payroll.pk, {})
    muster.payroll = payroll
