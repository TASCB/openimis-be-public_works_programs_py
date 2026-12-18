"""Read side of the muster roll page: one month of attendance for a subproject, day by day."""
import datetime

import graphene
from django.db.models import Count, Q
from graphene.types.generic import GenericScalar

from .payments import payment_stage
from individual.models import Group

from .apps import PublicWorksProgramsConfig as Config
from . import approvals
from .workflow import listed_members, programme_for, rate_for, region_of, require, scoped, today
from .workflow_models import (PwpDailyAttendance, PwpHousehold, PwpMuster, PwpMusterDay, PwpParticipant, PwpPayrollBatch,
                              PwpProgramme, PwpProgrammeMonth, PwpWageRate,
                              PwpWageSettings, PwpWorkflowEvent, PwpWorkingDaySettings)
from .workflow_schema import _households_with_members, _page, _place, _user_name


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


def _payroll_options(user, programme):
    from contribution_plan.models import PaymentPlan
    from django.contrib.contenttypes.models import ContentType
    from payment_cycle.models import PaymentCycle
    from payroll.models import PaymentPoint
    from payroll.payments_registry import PaymentMethodStorage
    from social_protection.models import BenefitPlan
    plan_type = ContentType.objects.get_for_model(BenefitPlan)
    return {
        "payment_plans": [{"id": str(plan.pk), "name": plan.name, "code": plan.code} for plan in PaymentPlan.objects.filter(
            is_deleted=False, benefit_plan_id=str(programme.benefit_plan_id), benefit_plan_type=plan_type)],
        "payment_cycles": [{"id": str(cycle.pk), "code": cycle.code, "start_date": str(cycle.start_date),
                            "end_date": str(cycle.end_date)} for cycle in PaymentCycle.objects.filter(
            is_deleted=False, status="ACTIVE").order_by("-start_date")[:100]],
        "payment_methods": [method["name"] for method in PaymentMethodStorage.get_all_available_payment_methods()],
        "payment_points": [{"id": str(point.pk), "name": point.name} for point in scoped(
            PaymentPoint.objects.filter(is_deleted=False), user)[:500]],
    }


STATUSES = ("DRAFT", "RETURNED", "IN_REVIEW", "APPROVED")


def _setting(obj, fields):
    if obj is None:
        return None
    result = {field: str(getattr(obj, field)) for field in fields}
    result.update(updated_at=obj.updated_at.isoformat())
    return result


class PwpMusterQuery(graphene.ObjectType):
    pwp_musters = GenericScalar(
        programme_id=graphene.UUID(), status=graphene.String(), period=graphene.String(), search=graphene.String(),
        first=graphene.Int(), offset=graphene.Int(),
        description="Muster rolls of the user's area, newest month first, with progress, amount and payroll.")
    pwp_programme_settings = GenericScalar(
        description="Each active programme with its daily wage and working-day limits, or none when not set.")

    pwp_payroll_periods = GenericScalar(
        programme_id=graphene.UUID(),
        description="Each programme and month with muster rolls, over every location: how many are approved and "
                    "waiting, still open or paid, what an approved period comes to, the same by region, and its "
                    "payroll once generated.")
    pwp_payroll_options = GenericScalar(programme_id=graphene.UUID(required=True))

    def resolve_pwp_payroll_periods(self, info, programme_id=None):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        visible = scoped(PwpMuster.objects.filter(spd__programme__is_active=True), user, "spd__location")
        if programme_id:
            visible = visible.filter(spd__programme_id=programme_id)
        # a month's payroll covers every location, so a month the user sees counts every muster roll in it, also
        # those outside the user's area: a month is ready only when all of them are approved
        keys = set(visible.values_list("spd__programme_id", "year", "month").distinct())
        musters = PwpMuster.objects.filter(spd__programme_id__in={key[0] for key in keys}).select_related(
            "spd__programme", "spd__location__parent__parent__parent")
        musters = [muster for muster in musters if (muster.spd.programme_id, muster.year, muster.month) in keys]
        present = {row["muster_id"]: row for row in PwpDailyAttendance.objects.filter(
            muster__in=musters, present=True).values("muster_id").annotate(days=Count("pk"))}
        households = {}
        for muster_id, enrollment_id in PwpDailyAttendance.objects.filter(muster__in=musters, present=True).values_list(
                "muster_id", "enrollment_id").distinct():
            households.setdefault(muster_id, set()).add(enrollment_id)
        batches = {(b.programme_id, b.year, b.month): b for b in PwpPayrollBatch.objects.select_related(
            "payroll", "created_by")}
        def blank():
            return {"musters": 0, "approved": 0, "open": [], "paid": 0, "present_days": 0, "amount": 0,
                    "households": set()}

        periods = {}
        for muster in musters:
            region = region_of(muster.spd.location)
            key = (muster.spd.programme_id, muster.year, muster.month)
            period = periods.setdefault(key, {
                "programme": {"id": str(muster.spd.programme_id), "code": muster.spd.programme.code,
                              "name": muster.spd.programme.name},
                "year": muster.year, "month": muster.month, "regions": {}, **blank()})
            name = region.name if region else ""
            place = period["regions"].setdefault(name, {"name": name, **blank()})
            days = present.get(muster.pk, {}).get("days", 0)
            for row in (period, place):
                row["musters"] += 1
                if muster.payroll_id:
                    row["paid"] += 1
                elif muster.status == "APPROVED":
                    row["approved"] += 1
                    row["present_days"] += days
                    row["amount"] += days * muster.daily_wage
                    row["households"] |= households.get(muster.pk, set())
                else:
                    row["open"].append({"id": str(muster.pk), "spd": muster.spd.name, "status": muster.status,
                                        "region": name})
        rows = []
        for key, period in periods.items():
            batch = batches.get(key)
            for row in (period, *period["regions"].values()):
                row["households"] = len(row.pop("households"))
                row["amount"] = str(row["amount"])
            period["regions"] = sorted(period["regions"].values(), key=lambda row: row["name"])
            period["state"] = "PAID" if batch else "WAITING" if period["open"] else "READY" if period["approved"] else "EMPTY"
            period["payroll"] = None if batch is None else {
                "id": str(batch.payroll_id), "name": batch.payroll.name, "status": str(batch.payroll.status),
                "households": batch.households, "present_days": batch.present_days, "amount": str(batch.amount),
                "generated_by": _user_name(batch.created_by), "generated_at": batch.created_at.isoformat(),
                "batch_id": str(batch.pk), "batch_status": batch.status, "stage": payment_stage(batch)}
            rows.append(period)
        rows.sort(key=lambda row: (-row["year"], -row["month"], row["programme"]["code"]))
        return {"periods": rows, "can_generate": user.has_perms(Config.gql_pwp_payroll_perms)}

    def resolve_pwp_payroll_options(self, info, programme_id):
        user = info.context.user
        require(user, "gql_pwp_payroll_perms")
        return _payroll_options(user, programme_for(user, programme_id))

    def resolve_pwp_musters(self, info, programme_id=None, status=None, period=None, search=None, first=None,
                            offset=None):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        first, offset = _page(first, offset)
        musters = scoped(PwpMuster.objects.filter(spd__programme__is_active=True), user, "spd__location")
        if programme_id:
            musters = musters.filter(spd__programme_id=programme_id)
        if status == "PAYROLL":
            musters = musters.filter(payroll__isnull=False)
        elif status == "REVIEW":
            musters = musters.filter(status="IN_REVIEW")
        elif status == "AWAITING_PAYROLL":
            musters = musters.filter(status="APPROVED", payroll__isnull=True)
        elif status in STATUSES:
            musters = musters.filter(status=status)
        if period:
            year, month = (int(part) for part in str(period).split("-")[:2])
            musters = musters.filter(year=year, month=month)
        if search:
            musters = musters.filter(Q(spd__name__icontains=search) | Q(spd__location__name__icontains=search))
        total = musters.count()
        page = musters.select_related("spd__programme", "spd__location__parent__parent__parent", "payroll",
                                      "programme_month").annotate(
            days_completed=Count("days", filter=Q(days__status=PwpMusterDay.COMPLETED), distinct=True),
            present=Count("attendance", filter=Q(attendance__present=True), distinct=True),
        ).order_by("-year", "-month", "spd__name", "pk")[offset:offset + first]
        programmes = scoped(PwpProgramme.objects.filter(is_active=True), user).order_by("name")
        return {"total_count": total, "programmes": [{"id": str(p.pk), "code": p.code, "name": p.name} for p in programmes[:200]],
                "musters": [{
                    "id": str(muster.pk), "year": muster.year, "month": muster.month, "status": muster.status,
                    "programme_month": muster.programme_month.number if muster.programme_month_id else None,
                    "maximum_days": muster.maximum_days, "days_completed": muster.days_completed,
                    "present": muster.present, "daily_wage": str(muster.daily_wage),
                    "amount": str(muster.present * muster.daily_wage),
                    "payroll": {"id": str(muster.payroll_id), "name": muster.payroll.name} if muster.payroll_id else None,
                    "spd": {"id": str(muster.spd_id), "name": muster.spd.name, "place": _place(muster.spd.location)},
                    "programme": {"id": str(muster.spd.programme_id), "code": muster.spd.programme.code,
                                  "name": muster.spd.programme.name},
                } for muster in page]}

    def resolve_pwp_programme_settings(self, info):
        user = info.context.user
        require(user, "gql_pwp_settings_manage_perms")
        programmes = scoped(PwpProgramme.objects.filter(is_active=True), user).order_by("name")
        wages = {wage.programme_id: wage for wage in PwpWageSettings.objects.filter(programme__in=programmes)}
        limits = {limit.programme_id: limit for limit in PwpWorkingDaySettings.objects.filter(programme__in=programmes)}
        rates, months = {}, {}
        for rate in PwpWageRate.objects.filter(programme__in=programmes).order_by("-effective_from"):
            rates.setdefault(rate.programme_id, []).append({
                "id": str(rate.pk), "effective_from": str(rate.effective_from)[:7], "daily_wage": str(rate.daily_wage),
                "started": rate.effective_from <= today()})
        for month in PwpProgrammeMonth.objects.filter(programme__in=programmes).annotate(
                used=Count("musters")).order_by("number"):
            months.setdefault(month.programme_id, []).append({
                "id": str(month.pk), "number": month.number, "period": f"{month.year}-{month.month:02d}",
                "is_active": month.is_active, "muster_rolls": month.used})
        from .workflow_models import PwpStaffRate
        staff_rates = {}
        for rate in PwpStaffRate.objects.filter(programme__in=programmes).order_by("kind", "-effective_from"):
            staff_rates.setdefault(rate.programme_id, []).append({
                "id": str(rate.pk), "kind": rate.kind, "effective_from": str(rate.effective_from)[:7],
                "daily_rate": str(rate.daily_rate), "started": rate.effective_from <= today()})
        day = today()
        rows = []
        for programme in programmes[:500]:
            current = rate_for(programme.pk, day.year, day.month)
            wage = _setting(wages.get(programme.pk), ["daily_wage"])
            if wage is not None and current is not None:
                wage["daily_wage"] = str(current)
            rows.append({
                "id": str(programme.pk), "code": programme.code, "name": programme.name,
                "start_date": str(programme.start_date), "end_date": str(programme.end_date),
                "wage": wage, "wage_rates": rates.get(programme.pk, []),
                "working_days": _setting(limits.get(programme.pk), ["maximum_monthly_days", "maximum_total_days"]),
                "months": months.get(programme.pk, []),
                "staff_rates": staff_rates.get(programme.pk, []),
            })
        return {"programmes": rows}

    pwp_muster = GenericScalar(
        muster_id=graphene.UUID(required=True),
        description="A muster roll: its approved participants by household, its working days and their attendance, "
                    "each member's days worked against the programme limits, its review and its payroll.")

    def resolve_pwp_muster(self, info, muster_id):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        muster = scoped(PwpMuster.objects.select_related(
            "spd__programme", "spd__sector", "spd__location__parent__parent__parent"), user,
            "spd__location").get(pk=muster_id)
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
        spans = {str(individual): (joined, exited) for individual, joined, exited in PwpParticipant.objects.filter(
            participant_list__spd=spd).values_list("individual_id", "joined_on", "exited_on")}
        households = []
        for row, enrollment in zip(_households_with_members([e.household for e in ordered]), ordered):
            members = [member for member in row["members"] if member["id"] in {str(pk) for pk in listed[enrollment.pk]}]
            for member in members:
                joined, exited = spans.get(member["id"], (None, None))
                member.update(days_total=total.get(member["id"], 0), days_month=monthly.get(member["id"], 0),
                              joined_on=str(joined) if joined else None, exited_on=str(exited) if exited else None)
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
            "programme_month": muster.programme_month.number if muster.programme_month_id else None,
            "maximum_days": muster.maximum_days, "maximum_monthly_days": muster.maximum_monthly_days,
            "maximum_total_days": muster.maximum_total_days, "daily_wage": str(muster.daily_wage),
            "payroll_id": str(muster.payroll_id) if muster.payroll_id else None,
            "review": approvals.review(muster, user),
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
        from .cmc_lsp import lsp_of
        from .cmc_lsp_schema import muster_staff
        result["staff"] = muster_staff(muster)
        lsp = lsp_of(user)
        permissions["lsp_capture"] = bool(lsp and lsp.assignments.filter(spd_id=spd.pk).exists()
                                          and user.has_perms(Config.gql_pwp_lsp_capture_perms))
        region = region_of(spd.location)
        result["region"] = {"id": region.pk, "name": region.name} if region else None
        if muster.payroll_id:
            payroll = muster.payroll
            result["payroll"] = {"id": str(payroll.pk), "name": payroll.name, "status": str(payroll.status)}
        return result
