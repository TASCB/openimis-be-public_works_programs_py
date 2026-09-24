import datetime

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from core.validation import BaseModelValidation, ObjectExistsValidationMixin
from public_works_programs.apps import PublicWorksProgramsConfig
from public_works_programs.models import WorkAttendance
from social_protection.models import Beneficiary, BeneficiaryStatus, Project


class WorkAttendanceValidation(BaseModelValidation, ObjectExistsValidationMixin):
    OBJECT_TYPE = WorkAttendance

    @classmethod
    def validate_create(cls, user, **data):
        errors = validate_work_attendance(data)
        if errors:
            raise ValidationError(errors)

    @classmethod
    def validate_update(cls, user, **data):
        cls.validate_object_exists(data.get('id'))
        existing = WorkAttendance.objects.get(id=data['id'])
        # Project and beneficiary are fixed after creation, only the day's details change
        merged = {
            'project_id': existing.project_id,
            'beneficiary_id': existing.beneficiary_id,
            'work_date': existing.work_date,
            'hours_worked': existing.hours_worked,
            **{k: v for k, v in data.items() if k not in ('project_id', 'beneficiary_id')},
        }
        errors = validate_work_attendance(merged, exclude_id=existing.id)
        if errors:
            raise ValidationError(errors)

    @classmethod
    def validate_delete(cls, user, **data):
        cls.validate_object_exists(data.get('id'))


def validate_work_attendance(data, exclude_id=None):
    project = Project.objects.filter(id=data.get('project_id'), is_deleted=False).first()
    if not project:
        return [{"message": _("Project not found.")}]

    beneficiary = Beneficiary.objects.filter(id=data.get('beneficiary_id'), is_deleted=False).first()
    if not beneficiary:
        return [{"message": _("Beneficiary not found.")}]

    errors = []
    allowed_statuses = PublicWorksProgramsConfig.work_attendance_allowed_project_statuses or []
    if project.status not in allowed_statuses:
        errors.append({"message": _("Attendance cannot be recorded for a project with status %(status)s.") % {
            'status': project.status,
        }})

    if beneficiary.project_id != project.id or beneficiary.status != BeneficiaryStatus.ACTIVE:
        errors.append({"message": _("Beneficiary is not an active worker enrolled in this project.")})

    work_date = _as_date(data.get('work_date'))
    if work_date is None:
        errors.append({"message": _("Work date is required.")})
    elif work_date > datetime.date.today():
        errors.append({"message": _("Work date cannot be in the future.")})
    else:
        duplicates = WorkAttendance.objects.filter(
            project_id=project.id, beneficiary_id=beneficiary.id, work_date=work_date, is_deleted=False,
        )
        if exclude_id:
            duplicates = duplicates.exclude(id=exclude_id)
        if duplicates.exists():
            errors.append({"message": _("Attendance for %(work_date)s is already recorded for this worker on this project.") % {
                'work_date': work_date.isoformat(),
            }})

    hours_worked = data.get('hours_worked')
    if hours_worked is not None and not (0 <= float(hours_worked) <= 24):
        errors.append({"message": _("Hours worked must be between 0 and 24.")})

    return errors


def _as_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, str):
        return datetime.date.fromisoformat(value[:10])
    return value
