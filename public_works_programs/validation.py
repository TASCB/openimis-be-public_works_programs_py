import datetime

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from core.validation import BaseModelValidation, ObjectExistsValidationMixin
from public_works_programs.apps import PublicWorksProgramsConfig
from public_works_programs.dates import local_today
from location.models import Location
from public_works_programs.models import (
    ProjectActivity, ProjectActivityStatus, WorkAttendance,
)
from social_protection.models import Activity, Beneficiary, BeneficiaryStatus, Project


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
            'activity_id': existing.activity_id,
            **{k: v for k, v in data.items() if k not in ('project_id', 'beneficiary_id')},
        }
        errors = _pay_sheet_lock_errors(existing.project_id, existing.work_date) \
            or validate_work_attendance(merged, exclude_id=existing.id)
        if errors:
            raise ValidationError(errors)

    @classmethod
    def validate_delete(cls, user, **data):
        cls.validate_object_exists(data.get('id'))
        existing = WorkAttendance.objects.get(id=data['id'])
        errors = _pay_sheet_lock_errors(existing.project_id, existing.work_date)
        if errors:
            raise ValidationError(errors)


def _pay_sheet_lock_errors(project_id, *work_dates):
    """Attendance inside a submitted, approved or paid pay period can no longer change."""
    # imported here: pay_sheets imports this module's siblings and would otherwise import in a circle
    from public_works_programs.pay_sheets import locked_pay_sheet
    for work_date in work_dates:
        sheet = locked_pay_sheet(project_id, _as_date(work_date))
        if sheet:
            return [{"message": _(
                "Attendance for %(day)s is locked: the pay sheet for %(start)s to %(end)s is %(status)s."
            ) % {
                'day': _as_date(work_date).isoformat(), 'start': sheet.period_start.isoformat(),
                'end': sheet.period_end.isoformat(), 'status': sheet.status.lower(),
            }}]
    return []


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
    elif work_date > local_today():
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

    if work_date is not None:
        errors.extend(_pay_sheet_lock_errors(project.id, work_date))

    hours_worked = data.get('hours_worked')
    if hours_worked is not None and not (0 <= float(hours_worked) <= 24):
        errors.append({"message": _("Hours worked must be between 0 and 24.")})

    activity_id = data.get('activity_id')
    if activity_id:
        errors.extend(_validate_attendance_activity(activity_id, project, work_date))

    return errors


def _validate_attendance_activity(activity_id, project, work_date):
    activity = ProjectActivity.objects.filter(id=activity_id, is_deleted=False).first()
    if not activity or activity.project_id != project.id:
        return [{"message": _("The activity does not belong to this project.")}]
    if activity.status == ProjectActivityStatus.CANCELLED:
        return [{"message": _("Attendance cannot be recorded against a cancelled activity.")}]
    if work_date is not None and (
        (activity.start_date and work_date < activity.start_date)
        or (activity.end_date and work_date > activity.end_date)
    ):
        return [{"message": _("Work date is outside the dates of activity %(name)s.") % {'name': activity.name}}]
    return []


class ActivityTypeValidation(BaseModelValidation, ObjectExistsValidationMixin):
    """Catalogue of activity types (social_protection Activity) that projects are classified with."""
    OBJECT_TYPE = Activity

    @classmethod
    def validate_create(cls, user, **data):
        errors = _validate_activity_type_name(data.get('name'))
        if errors:
            raise ValidationError(errors)

    @classmethod
    def validate_update(cls, user, **data):
        cls.validate_object_exists(data.get('id'))
        if 'name' in data:
            errors = _validate_activity_type_name(data.get('name'), exclude_id=data['id'])
            if errors:
                raise ValidationError(errors)

    @classmethod
    def validate_delete(cls, user, **data):
        cls.validate_object_exists(data.get('id'))
        in_use = Project.objects.filter(activity_id=data['id'], is_deleted=False).count()
        if in_use:
            raise ValidationError(_("This activity type is used by %(count)s project(s) and cannot be deleted.") % {
                'count': in_use,
            })

    @classmethod
    def validate_restore(cls, user, **data):
        cls.validate_object_exists(data.get('id'))
        activity_type = Activity.objects.get(id=data['id'])
        if not activity_type.is_deleted:
            raise ValidationError(_("Activity type \"%(name)s\" is not deleted.") % {'name': activity_type.name})
        clash = Activity.objects.filter(name__iexact=activity_type.name, is_deleted=False).exclude(id=activity_type.id)
        if clash.exists():
            raise ValidationError(_("An activity type named \"%(name)s\" already exists.") % {'name': clash.first().name})


def _validate_activity_type_name(name, exclude_id=None):
    if not name or not name.strip():
        return [{"message": _("Name is required.")}]
    # the name is unique across the whole table, deleted rows included
    same_name = Activity.objects.filter(name__iexact=name.strip())
    if exclude_id:
        same_name = same_name.exclude(id=exclude_id)
    existing = same_name.first()
    if existing and existing.is_deleted:
        return [{"message": _("A deleted activity type is already named \"%(name)s\"; restore it instead.") % {
            'name': existing.name,
        }}]
    if existing:
        return [{"message": _("An activity type named \"%(name)s\" already exists.") % {'name': existing.name}}]
    return []


class ProjectActivityValidation(BaseModelValidation, ObjectExistsValidationMixin):
    OBJECT_TYPE = ProjectActivity

    @classmethod
    def validate_create(cls, user, **data):
        errors = validate_project_activity(data)
        if errors:
            raise ValidationError(errors)

    @classmethod
    def validate_update(cls, user, **data):
        cls.validate_object_exists(data.get('id'))
        existing = ProjectActivity.objects.get(id=data['id'])
        # the project is fixed after creation
        merged = {
            'project_id': existing.project_id,
            'name': existing.name,
            'location_id': existing.location_id,
            'start_date': existing.start_date,
            'end_date': existing.end_date,
            'status': existing.status,
            **{k: v for k, v in data.items() if k != 'project_id'},
        }
        errors = validate_project_activity(merged, exclude_id=existing.id)
        if errors:
            raise ValidationError(errors)

    @classmethod
    def validate_delete(cls, user, **data):
        cls.validate_object_exists(data.get('id'))
        recorded = WorkAttendance.objects.filter(activity_id=data['id'], is_deleted=False).count()
        if recorded:
            raise ValidationError(_(
                "%(count)s attendance record(s) are linked to this activity; remove the link or delete them first."
            ) % {'count': recorded})


def validate_project_activity(data, exclude_id=None):
    project = Project.objects.filter(id=data.get('project_id'), is_deleted=False).first()
    if not project:
        return [{"message": _("Project not found.")}]

    errors = []
    editable_statuses = PublicWorksProgramsConfig.project_activity_editable_project_statuses or []
    if project.status not in editable_statuses:
        errors.append({"message": _("Activities cannot be changed on a project with status %(status)s.") % {
            'status': project.status,
        }})

    name = (data.get('name') or '').strip()
    if not name:
        errors.append({"message": _("Name is required.")})
    else:
        duplicates = ProjectActivity.objects.filter(project_id=project.id, name__iexact=name, is_deleted=False)
        if exclude_id:
            duplicates = duplicates.exclude(id=exclude_id)
        if duplicates.exists():
            errors.append({"message": _("This project already has an activity named \"%(name)s\".") % {'name': name}})

    start_date, end_date = _as_date(data.get('start_date')), _as_date(data.get('end_date'))
    if start_date and end_date and end_date < start_date:
        errors.append({"message": _("End date cannot be before start date.")})

    location_id = data.get('location_id')
    if location_id and not _is_within(location_id, project.location_id):
        errors.append({"message": _("The activity location must be the project location or a location within it.")})

    return errors


def _is_within(location_id, ancestor_id):
    if location_id == ancestor_id:
        return True
    return any(parent.id == ancestor_id for parent in Location.objects.parents(location_id))


def _as_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, str):
        return datetime.date.fromisoformat(value[:10])
    return value
