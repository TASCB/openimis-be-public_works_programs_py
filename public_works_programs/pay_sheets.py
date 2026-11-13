"""Cash-for-work pay: turning attendance into pay sheets.

Rules (see also the PaySheet model):

* Only PRESENT attendance is paid. A day with hours recorded counts as hours / hours_per_day,
  at most one day; a day without hours counts as one day.
* A worker is paid at most `project.working_days` days in total, over all pay sheets of the project
  that are not rejected.
* Pay periods of one project do not overlap, rejected sheets aside.
* While a sheet is submitted, approved or paid, attendance in its period is locked
  (`locked_pay_sheet` is used by the attendance validation).
"""
import datetime
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils.translation import gettext as _

from core.services.utils import output_exception, output_result_success
from public_works_programs.apps import PublicWorksProgramsConfig
from public_works_programs.dates import local_today
from public_works_programs.models import (
    PaySheet, PaySheetLine, PaySheetStatus, WorkAttendance, WorkAttendanceStatus,
)
from social_protection.models import Project

CENT = Decimal("0.01")
ONE_DAY = Decimal(1)

# Sheets whose days count towards a worker's cap and block an overlapping period
COUNTING_STATUSES = [
    PaySheetStatus.DRAFT, PaySheetStatus.SUBMITTED, PaySheetStatus.APPROVED, PaySheetStatus.PAID,
]
# Sheets that freeze the attendance of their period
LOCKING_STATUSES = [PaySheetStatus.SUBMITTED, PaySheetStatus.APPROVED, PaySheetStatus.PAID]


def _money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def locked_pay_sheet(project_id, work_date):
    """The submitted, approved or paid pay sheet that covers this day of the project, if any."""
    if not project_id or not work_date:
        return None
    return PaySheet.objects.filter(
        project_id=project_id, is_deleted=False, status__in=LOCKING_STATUSES,
        period_start__lte=work_date, period_end__gte=work_date,
    ).first()


def compute_lines(project, period_start, period_end, daily_rate, hours_per_day, exclude_sheet_id=None):
    """
    What each worker with present days in the period is owed.
    Returns a list of dicts: beneficiary_id, days_worked, days_paid, amount.
    """
    daily_rate, hours_per_day = Decimal(daily_rate), Decimal(hours_per_day)
    days = defaultdict(Decimal)
    attendance = WorkAttendance.objects.filter(
        project=project, is_deleted=False, status=WorkAttendanceStatus.PRESENT,
        work_date__gte=period_start, work_date__lte=period_end,
    ).values_list("beneficiary_id", "hours_worked")
    for beneficiary_id, hours_worked in attendance:
        days[beneficiary_id] += ONE_DAY if hours_worked is None else min(Decimal(hours_worked) / hours_per_day, ONE_DAY)

    already_paid = PaySheetLine.objects.filter(
        pay_sheet__project=project, pay_sheet__is_deleted=False, pay_sheet__status__in=COUNTING_STATUSES,
        beneficiary_id__in=list(days.keys()),
    )
    if exclude_sheet_id:
        already_paid = already_paid.exclude(pay_sheet_id=exclude_sheet_id)
    paid_before = {
        row["beneficiary_id"]: row["days"] or Decimal(0)
        for row in already_paid.values("beneficiary_id").annotate(days=Sum("days_paid"))
    }

    cap = Decimal(project.working_days)
    lines = []
    for beneficiary_id, worked in days.items():
        worked = _money(worked)
        remaining = max(cap - paid_before.get(beneficiary_id, Decimal(0)), Decimal(0))
        paid = min(worked, remaining)
        lines.append({
            "beneficiary_id": beneficiary_id,
            "days_worked": worked,
            "days_paid": paid,
            "amount": _money(paid * daily_rate),
        })
    return lines


class PaySheetService:
    """Every method returns the usual service result: {'success': bool, 'message', 'detail', 'data'}."""

    def __init__(self, user):
        self.user = user

    def prepare(self, project_id, period_start, period_end, daily_rate, hours_per_day=None):
        return self._run("prepare", lambda: self._prepare(project_id, period_start, period_end, daily_rate, hours_per_day))

    def recalculate(self, sheet_id):
        return self._run("recalculate", lambda: self._recalculate(self._get(sheet_id, PaySheetStatus.DRAFT)))

    def submit(self, sheet_id):
        return self._run("submit", lambda: self._submit(self._get(sheet_id, PaySheetStatus.DRAFT)))

    def approve(self, sheet_id):
        return self._run("approve", lambda: self._approve(self._get(sheet_id, PaySheetStatus.SUBMITTED)))

    def reject(self, sheet_id, reason):
        return self._run("reject", lambda: self._reject(self._get(sheet_id, PaySheetStatus.SUBMITTED), reason))

    def mark_paid(self, sheet_id, payment_reference, paid_at):
        return self._run("mark as paid", lambda: self._mark_paid(
            self._get(sheet_id, PaySheetStatus.APPROVED), payment_reference, paid_at))

    def delete(self, sheet_id):
        return self._run("delete", lambda: self._delete(self._get(sheet_id, PaySheetStatus.DRAFT, PaySheetStatus.REJECTED)))

    # --- steps

    def _prepare(self, project_id, period_start, period_end, daily_rate, hours_per_day):
        project = Project.objects.filter(id=project_id, is_deleted=False).first()
        if not project:
            raise ValidationError(_("Project not found."))
        if not period_start or not period_end:
            raise ValidationError(_("Both period dates are required."))
        if period_end < period_start:
            raise ValidationError(_("The period cannot end before it starts."))
        if period_end > local_today():
            raise ValidationError(_("The period cannot end in the future: its attendance is not complete yet."))
        if daily_rate is None or Decimal(daily_rate) <= 0:
            raise ValidationError(_("The daily rate must be more than zero."))
        if hours_per_day is None:
            hours_per_day = PublicWorksProgramsConfig.pay_sheet_default_hours_per_day or 8
        if not (0 < Decimal(hours_per_day) <= 24):
            raise ValidationError(_("Hours per day must be between 0 and 24."))

        overlapping = PaySheet.objects.filter(
            project=project, is_deleted=False, status__in=COUNTING_STATUSES,
            period_start__lte=period_end, period_end__gte=period_start,
        ).first()
        if overlapping:
            raise ValidationError(
                _("This project already has a pay sheet for %(start)s to %(end)s, which overlaps this period.") % {
                    "start": overlapping.period_start.isoformat(), "end": overlapping.period_end.isoformat(),
                })

        sheet = PaySheet(
            project=project, period_start=period_start, period_end=period_end,
            daily_rate=_money(daily_rate), hours_per_day=_money(hours_per_day),
        )
        sheet.save(user=self.user)
        self._fill(sheet)
        self._save(sheet)
        return sheet

    def _fill(self, sheet):
        """Replace the sheet's lines with a fresh calculation and set its totals (the caller saves)."""
        lines = compute_lines(
            sheet.project, sheet.period_start, sheet.period_end, sheet.daily_rate, sheet.hours_per_day,
            exclude_sheet_id=sheet.id,
        )
        if not lines:
            raise ValidationError(_("No worker was present in this period, so there is nothing to pay."))
        PaySheetLine.objects.filter(pay_sheet=sheet).delete()
        PaySheetLine.objects.bulk_create([PaySheetLine(pay_sheet=sheet, **line) for line in lines])
        sheet.worker_count = len(lines)
        sheet.total_days = sum((line["days_paid"] for line in lines), Decimal(0))
        sheet.total_amount = sum((line["amount"] for line in lines), Decimal(0))

    def _recalculate(self, sheet):
        self._fill(sheet)
        self._save(sheet)
        return sheet

    def _submit(self, sheet):
        # Attendance may have changed since the draft was prepared: submit what is true now.
        self._fill(sheet)
        sheet.status = PaySheetStatus.SUBMITTED
        sheet.submitted_at = datetime.datetime.now()
        sheet.rejection_reason = None
        self._save(sheet)
        return sheet

    def _approve(self, sheet):
        if PublicWorksProgramsConfig.pay_sheet_approver_must_differ and sheet.user_created_id == self.user.id:
            raise ValidationError(_("A pay sheet must be approved by someone other than the person who prepared it."))
        sheet.status = PaySheetStatus.APPROVED
        sheet.approved_by = self.user
        sheet.approved_at = datetime.datetime.now()
        self._save(sheet)
        return sheet

    def _reject(self, sheet, reason):
        if not reason or not reason.strip():
            raise ValidationError(_("Say why the pay sheet is rejected."))
        sheet.status = PaySheetStatus.REJECTED
        sheet.rejection_reason = reason.strip()
        self._save(sheet)
        return sheet

    def _mark_paid(self, sheet, payment_reference, paid_at):
        if not payment_reference or not payment_reference.strip():
            raise ValidationError(_("A payment reference is required."))
        if not paid_at:
            raise ValidationError(_("The payment date is required."))
        if paid_at > local_today():
            raise ValidationError(_("The payment date cannot be in the future."))
        sheet.status = PaySheetStatus.PAID
        sheet.payment_reference = payment_reference.strip()
        sheet.paid_at = paid_at
        self._save(sheet)
        return sheet

    def _delete(self, sheet):
        sheet.delete(user=self.user)
        return sheet

    # --- helpers

    def _get(self, sheet_id, *allowed_statuses):
        sheet = PaySheet.objects.filter(id=sheet_id, is_deleted=False).first()
        if not sheet:
            raise ValidationError(_("Pay sheet not found."))
        if sheet.status not in allowed_statuses:
            raise ValidationError(_("This cannot be done to a pay sheet with status %(status)s.") % {"status": sheet.status})
        return sheet

    def _save(self, sheet):
        # HistoryModel refuses to save a record in which nothing changed
        if sheet.is_dirty(check_relationship=True):
            sheet.save(user=self.user)

    def _run(self, action, step):
        try:
            with transaction.atomic():
                sheet = step()
            return output_result_success({"id": str(sheet.id), "status": str(sheet.status)})
        except ValidationError as exc:
            message = "; ".join(exc.messages)
            return {"success": False, "message": f"Failed to {action} pay sheet", "detail": message, "data": ""}
        except Exception as exc:
            return output_exception(model_name="PaySheet", method=action, exception=exc)
