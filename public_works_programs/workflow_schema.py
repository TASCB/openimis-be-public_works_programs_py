"""A shared, permission-checked API for the PWP web workspace and mobile capture."""
import graphene
from graphene.types.generic import GenericScalar
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError
from django.db.models import Prefetch
from individual.models import Group, GroupIndividual
from location.models import Location
from .apps import PublicWorksProgramsConfig as Config
from .workflow import (MAX_REGISTERED_HOUSEHOLDS, execute, pmt_eligible, programme_for,
                       registration_locations, require, scoped, with_eligible_member)
from .workflow_models import PwpProgramme, PwpWageSettings, PwpWorkingDaySettings, PwpHousehold, PwpSpd, PwpMuster, PwpWorkflowEvent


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
        if remaining and result["permissions"]["capture"]:
            offset = max(0, offset or 0)
            candidates = Group.get_queryset(Group.objects.filter(
                is_deleted=False, location_id__in=registration_locations(programme),
            ).exclude(pk__in=registered.values("household_id")), user)
            candidates = with_eligible_member(candidates)
            if search:
                candidates = candidates.filter(code__icontains=search)
            candidates = list(candidates.order_by("code", "pk")[offset:offset + 501])
            for group in candidates[:500]:
                try:
                    score = (group.json_ext or {}).get("pmt_score_household")
                    if pmt_eligible(score, programme.pmt_cutoff):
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
        object_ids = [programme.pk]
        if spd_id:
            object_ids.append(spds.get(pk=spd_id).pk)
        if muster_id:
            object_ids.append(muster.pk)
        result["events"] = [row(e, "object_id action from_status to_status comment created_at created_by_id")
            for e in PwpWorkflowEvent.objects.filter(object_id__in=object_ids).order_by("-created_at")[:100]]
        return result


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
