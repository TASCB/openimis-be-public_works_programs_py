"""Read side of the muster roll page: one month of attendance for a subproject, day by day."""
import datetime

import graphene
from django.db.models import Count
from graphene.types.generic import GenericScalar
from individual.models import Group

from .apps import PublicWorksProgramsConfig as Config
from .workflow import listed_members, require, scoped, today
from .workflow_models import PwpDailyAttendance, PwpHousehold, PwpMuster, PwpMusterDay, PwpWorkflowEvent
from .workflow_schema import _households_with_members, _place, _user_name


def _suggested_date(muster, used):
    """The day after the latest recorded date (or the start of the month / SPD), skipping used dates; never in the
    future and never past the month or the SPD."""
    spd = muster.spd
    first = max(datetime.date(muster.year, muster.month, 1), spd.start_date)
    last = min((datetime.date(muster.year + muster.month // 12, muster.month % 12 + 1, 1) - datetime.timedelta(days=1)),
               spd.end_date, today())
    candidate = max(used) + datetime.timedelta(days=1) if used else first
    while candidate <= last and candidate in used:
        candidate += datetime.timedelta(days=1)
    return str(candidate) if first <= candidate <= last else None


def _payroll_options(user, muster):
    from contribution_plan.models import PaymentPlan
    from django.contrib.contenttypes.models import ContentType
    from payment_cycle.models import PaymentCycle
    from payroll.models import PaymentPoint
    from payroll.payments_registry import PaymentMethodStorage
    from social_protection.models import BenefitPlan
    plan_type = ContentType.objects.get_for_model(BenefitPlan)
    return {
        "payment_plans": [{"id": str(plan.pk), "name": plan.name, "code": plan.code} for plan in PaymentPlan.objects.filter(
            is_deleted=False, benefit_plan_id=str(muster.spd.programme.benefit_plan_id), benefit_plan_type=plan_type)],
        "payment_cycles": [{"id": str(cycle.pk), "code": cycle.code, "start_date": str(cycle.start_date),
                            "end_date": str(cycle.end_date)} for cycle in PaymentCycle.objects.filter(
            is_deleted=False, status="ACTIVE").order_by("-start_date")[:100]],
        "payment_methods": [method["name"] for method in PaymentMethodStorage.get_all_available_payment_methods()],
        "payment_points": [{"id": str(point.pk), "name": point.name} for point in scoped(
            PaymentPoint.objects.filter(is_deleted=False), user)[:500]],
    }


class PwpMusterQuery(graphene.ObjectType):
    pwp_muster = GenericScalar(
        muster_id=graphene.UUID(required=True),
        description="A muster roll: its approved participants by household, its working days and their attendance, "
                    "each member's days worked against the programme limits, its review and its payroll.")

    def resolve_pwp_muster(self, info, muster_id):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        muster = scoped(PwpMuster.objects.select_related(
            "spd__programme", "spd__sector", "spd__location__parent__parent__parent", "paa_approved_by",
            "tmu_approved_by"), user, "spd__location").get(pk=muster_id)
        spd = muster.spd
        permissions = {name: user.has_perms(getattr(Config, key)) for name, key in {
            "capture": "gql_pwp_capture_perms", "paa": "gql_pwp_paa_approve_perms",
            "tmu": "gql_pwp_tmu_approve_perms", "payroll": "gql_pwp_payroll_perms"}.items()}

        listed = listed_members(spd)
        enrollments = {enrollment.pk: enrollment for enrollment in PwpHousehold.objects.filter(
            pk__in=list(listed), household__in=Group.get_queryset(None, user)).select_related(
            "household__location__parent__parent__parent", "beneficiary")}
        ordered = sorted(enrollments.values(), key=lambda enrollment: enrollment.household.code)
        member_ids = [member for members in listed.values() for member in members]
        worked = PwpDailyAttendance.objects.filter(worker_id__in=member_ids, present=True,
                                                   muster__spd__programme_id=spd.programme_id)
        total = {str(worker): n for worker, n in worked.values("worker_id").annotate(n=Count("pk")).values_list(
            "worker_id", "n")}
        monthly = {str(worker): n for worker, n in worked.filter(
            work_date__year=muster.year, work_date__month=muster.month).values("worker_id").annotate(
            n=Count("pk")).values_list("worker_id", "n")}
        households = []
        for row, enrollment in zip(_households_with_members([e.household for e in ordered]), ordered):
            members = [member for member in row["members"] if member["id"] in {str(pk) for pk in listed[enrollment.pk]}]
            for member in members:
                member.update(days_total=total.get(member["id"], 0), days_month=monthly.get(member["id"], 0))
            households.append({"enrollment_id": str(enrollment.pk), "code": row["code"], "head": row["head"],
                               "place": row["place"], "active": enrollment.beneficiary.status == "ACTIVE",
                               "members": members})

        days = {day.day_number: day for day in muster.days.all()}
        attendance = list(muster.attendance.order_by("work_date"))
        by_date = {}
        for record in attendance:
            by_date.setdefault(record.work_date, []).append(record)
        day_rows = []
        for number in range(1, muster.maximum_days + 1):
            day = days.get(number)
            records = by_date.get(day.work_date, []) if day else []
            day_rows.append({"number": number, "date": str(day.work_date) if day else None,
                             "status": day.status if day else None,
                             "present": sum(1 for record in records if record.present),
                             "absent": sum(1 for record in records if not record.present),
                             "recorded": len(records)})
        present_days = sum(1 for record in attendance if record.present)
        events = PwpWorkflowEvent.objects.filter(object_id=muster.pk).select_related("created_by").order_by("-created_at")
        result = {
            "id": str(muster.pk), "year": muster.year, "month": muster.month, "status": muster.status,
            "maximum_days": muster.maximum_days, "maximum_monthly_days": muster.maximum_monthly_days,
            "maximum_total_days": muster.maximum_total_days, "daily_wage": str(muster.daily_wage),
            "payroll_id": str(muster.payroll_id) if muster.payroll_id else None,
            "paa_approved_by": _user_name(muster.paa_approved_by) if muster.paa_approved_by_id else None,
            "tmu_approved_by": _user_name(muster.tmu_approved_by) if muster.tmu_approved_by_id else None,
            "spd": {"id": str(spd.pk), "name": spd.name, "sector": spd.sector.name, "place": _place(spd.location),
                    "start_date": str(spd.start_date), "end_date": str(spd.end_date),
                    "programme": {"id": str(spd.programme_id), "code": spd.programme.code, "name": spd.programme.name}},
            "households": households, "days": day_rows,
            "attendance": [{"date": str(record.work_date), "enrollment_id": str(record.enrollment_id),
                            "worker_id": str(record.worker_id) if record.worker_id else None,
                            "present": record.present, "remarks": record.remarks} for record in attendance],
            "completed_days": sum(1 for day in days.values() if day.status == PwpMusterDay.COMPLETED),
            "present_days": present_days, "amount": str(present_days * muster.daily_wage),
            "suggested_date": _suggested_date(muster, {day.work_date for day in days.values()}),
            "today": str(today()), "permissions": permissions,
            "events": [{"id": str(event.pk), "object": "Muster roll", "action": event.action,
                        "from_status": event.from_status, "to_status": event.to_status, "comment": event.comment,
                        "by": _user_name(event.created_by), "at": event.created_at.isoformat()} for event in events[:200]],
        }
        if muster.payroll_id:
            payroll = muster.payroll
            result["payroll"] = {"id": str(payroll.pk), "name": payroll.name, "status": str(payroll.status)}
        elif muster.status == "APPROVED" and permissions["payroll"]:
            result.update(_payroll_options(user, muster))
        return result
