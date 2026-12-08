import uuid

from django.db import models
from django.db.models import Q
from django.utils.translation import gettext as _

from core import models as core_models
from core.models import UUIDModel, ObjectMutation, MutationLog
from location.models import Location
from social_protection.models import Beneficiary, Project


class ProjectActivityStatus(models.TextChoices):
    PLANNED = "PLANNED", _("PLANNED")
    IN_PROGRESS = "IN_PROGRESS", _("IN_PROGRESS")
    COMPLETED = "COMPLETED", _("COMPLETED")
    CANCELLED = "CANCELLED", _("CANCELLED")


class ProjectActivity(core_models.HistoryModel):
    """
    A concrete piece of work carried out within a project (Programme -> Project -> Activity),
    e.g. "Clear drainage, km 0-3". Not to be confused with social_protection's Activity, which is
    the catalogue of activity *types* a project is classified with.
    """
    project = models.ForeignKey(Project, models.DO_NOTHING, null=False, related_name="project_activities")
    name = models.CharField(max_length=255, null=False)
    description = models.CharField(max_length=1024, null=True, blank=True)
    # Where the work happens: the project's location or a location below it
    location = models.ForeignKey(Location, models.DO_NOTHING, null=True, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=ProjectActivityStatus.choices,
        default=ProjectActivityStatus.PLANNED,
        null=False,
    )

    class Meta:
        verbose_name_plural = "project activities"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "name"],
                condition=Q(is_deleted=False),
                name="unique_active_project_activity_name",
            ),
        ]

    def __str__(self):
        return f"{self.project} / {self.name}"


class ProjectActivityMutation(UUIDModel, ObjectMutation):
    project_activity = models.ForeignKey(ProjectActivity, models.DO_NOTHING, related_name='mutations')
    mutation = models.ForeignKey(MutationLog, models.DO_NOTHING, related_name='project_activity')


class WorkAttendanceStatus(models.TextChoices):
    PRESENT = "PRESENT", _("PRESENT")
    ABSENT = "ABSENT", _("ABSENT")
    EXCUSED = "EXCUSED", _("EXCUSED")


class WorkAttendance(core_models.HistoryModel):
    """
    One worker's attendance on one day of a public works project. Cash-for-work
    payments are computed from these records, so there is at most one active
    record per (project, beneficiary, work_date).
    """
    project = models.ForeignKey(Project, models.DO_NOTHING, null=False, related_name="work_attendances")
    beneficiary = models.ForeignKey(Beneficiary, models.DO_NOTHING, null=False, related_name="work_attendances")
    # Optional: the project activity the worker did that day
    activity = models.ForeignKey(
        ProjectActivity, models.DO_NOTHING, null=True, blank=True, related_name="work_attendances",
    )
    work_date = models.DateField(null=False)
    status = models.CharField(
        max_length=20,
        choices=WorkAttendanceStatus.choices,
        default=WorkAttendanceStatus.PRESENT,
        null=False,
    )
    hours_worked = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    remarks = models.CharField(max_length=1024, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "beneficiary", "work_date"],
                condition=Q(is_deleted=False),
                name="unique_active_work_attendance_per_day",
            ),
        ]

    def __str__(self):
        return f"{self.beneficiary} {self.work_date} {self.status}"

    @classmethod
    def get_queryset(cls, queryset, user):
        if queryset is None:
            queryset = cls.objects.all()
        # Location scoping is inherited from the beneficiary's individual
        beneficiaries = Beneficiary.get_queryset(None, user)
        return queryset.filter(beneficiary__in=beneficiaries)


class WorkAttendanceMutation(UUIDModel, ObjectMutation):
    work_attendance = models.ForeignKey(WorkAttendance, models.DO_NOTHING, related_name='mutations')
    mutation = models.ForeignKey(MutationLog, models.DO_NOTHING, related_name='work_attendance')


class PaySheetStatus(models.TextChoices):
    DRAFT = "DRAFT", _("DRAFT")
    SUBMITTED = "SUBMITTED", _("SUBMITTED")
    APPROVED = "APPROVED", _("APPROVED")
    REJECTED = "REJECTED", _("REJECTED")
    PAID = "PAID", _("PAID")


class PaySheet(core_models.HistoryModel):
    """
    Cash-for-work pay for one project over one period, worked out from the attendance records.

    DRAFT -> SUBMITTED -> APPROVED -> PAID, or SUBMITTED -> REJECTED. A sheet is prepared by one user
    (`user_created`) and approved by another. Periods of a project's sheets never overlap, except with
    rejected ones, so no day is paid twice.
    """
    project = models.ForeignKey(Project, models.DO_NOTHING, null=False, related_name="pay_sheets")
    period_start = models.DateField(null=False)
    period_end = models.DateField(null=False)
    daily_rate = models.DecimalField(max_digits=12, decimal_places=2, null=False)
    # A present day with hours recorded is paid as hours / hours_per_day, never more than one day
    hours_per_day = models.DecimalField(max_digits=4, decimal_places=2, null=False, default=8)
    status = models.CharField(
        max_length=20, choices=PaySheetStatus.choices, default=PaySheetStatus.DRAFT, null=False,
    )
    # Totals of the lines, kept on the sheet so lists do not have to add them up
    worker_count = models.PositiveIntegerField(null=False, default=0)
    total_days = models.DecimalField(max_digits=10, decimal_places=2, null=False, default=0)
    total_amount = models.DecimalField(max_digits=14, decimal_places=2, null=False, default=0)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        core_models.User, models.DO_NOTHING, null=True, blank=True, related_name="+",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=1024, null=True, blank=True)
    paid_at = models.DateField(null=True, blank=True)
    payment_reference = models.CharField(max_length=255, null=True, blank=True)

    def __str__(self):
        return f"{self.project} {self.period_start} to {self.period_end} ({self.status})"


class PaySheetLine(models.Model):
    """
    What one worker is paid on a pay sheet. Derived from attendance, so it carries no history of its own:
    lines are replaced whenever a draft sheet is recalculated.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pay_sheet = models.ForeignKey(PaySheet, models.CASCADE, null=False, related_name="lines")
    beneficiary = models.ForeignKey(Beneficiary, models.DO_NOTHING, null=False, related_name="pay_sheet_lines")
    # Present days in the period, after prorating by hours
    days_worked = models.DecimalField(max_digits=6, decimal_places=2, null=False)
    # days_worked limited by what is left of the project's working days for this worker
    days_paid = models.DecimalField(max_digits=6, decimal_places=2, null=False)
    amount = models.DecimalField(max_digits=12, decimal_places=2, null=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["pay_sheet", "beneficiary"], name="unique_worker_per_pay_sheet"),
        ]


class PaySheetMutation(UUIDModel, ObjectMutation):
    pay_sheet = models.ForeignKey(PaySheet, models.DO_NOTHING, related_name='mutations')
    mutation = models.ForeignKey(MutationLog, models.DO_NOTHING, related_name='pay_sheet')


# Register the household-first workflow models with Django.
from .workflow_models import (PwpProgramme, PwpWageSettings, PwpWorkingDaySettings, PwpHousehold, PwpSpd, PwpMuster, PwpDailyAttendance, PwpWorkflowEvent, PwpCmc, PwpCmcMember, PwpLsp, PwpLspAssignment, PwpStaffRate, PwpStaffAttendance, PwpSpdPhoto, PwpProgressUpdate, PwpCompletionReport, PwpCertificate)  # noqa: F401,E501
