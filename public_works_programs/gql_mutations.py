import graphene
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import transaction

from core.gql.gql_mutations.base_mutation import BaseHistoryModelCreateMutationMixin, BaseMutation, \
    BaseHistoryModelUpdateMutationMixin, BaseHistoryModelDeleteMutationMixin
from core.schema import OpenIMISMutation
from public_works_programs.apps import MODULE_NAME, PublicWorksProgramsConfig
from public_works_programs.models import (
    PaySheet, PaySheetMutation, ProjectActivity, ProjectActivityMutation, ProjectActivityStatus,
    WorkAttendance, WorkAttendanceMutation, WorkAttendanceStatus,
)
from public_works_programs.pay_sheets import PaySheetService
from public_works_programs.services import ActivityTypeService, ProjectActivityService, WorkAttendanceService
from location.models import Location
from social_protection.apps import SocialProtectionConfig
from social_protection.models import Activity, Project
from public_works_programs import project_implementation


class WorkAttendanceStatusEnum(graphene.Enum):
    PRESENT = WorkAttendanceStatus.PRESENT
    ABSENT = WorkAttendanceStatus.ABSENT
    EXCUSED = WorkAttendanceStatus.EXCUSED


class ProjectActivityStatusEnum(graphene.Enum):
    PLANNED = ProjectActivityStatus.PLANNED
    IN_PROGRESS = ProjectActivityStatus.IN_PROGRESS
    COMPLETED = ProjectActivityStatus.COMPLETED
    CANCELLED = ProjectActivityStatus.CANCELLED


def _check_perms(user, perms):
    if isinstance(user, AnonymousUser) or not user.has_perms(perms):
        raise ValidationError("mutation.authentication_required")


def _pop_client_mutation_fields(data):
    data.pop("client_mutation_label", None)
    return data.pop("client_mutation_id", None)


class CreateWorkAttendanceInputType(OpenIMISMutation.Input):
    project_id = graphene.UUID(required=True)
    beneficiary_id = graphene.UUID(required=True)
    activity_id = graphene.UUID(required=False)
    work_date = graphene.Date(required=True)
    status = graphene.Field(WorkAttendanceStatusEnum, required=False)
    hours_worked = graphene.Decimal(required=False)
    remarks = graphene.String(required=False, max_length=1024)


class UpdateWorkAttendanceInputType(OpenIMISMutation.Input):
    id = graphene.UUID(required=True)
    # send null to unlink the activity
    activity_id = graphene.UUID(required=False)
    work_date = graphene.Date(required=False)
    status = graphene.Field(WorkAttendanceStatusEnum, required=False)
    hours_worked = graphene.Decimal(required=False)
    remarks = graphene.String(required=False, max_length=1024)


class CreateWorkAttendanceMutation(BaseHistoryModelCreateMutationMixin, BaseMutation):
    _mutation_class = "CreateWorkAttendanceMutation"
    _mutation_module = MODULE_NAME
    _model = WorkAttendance

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_work_attendance_create_perms)

    @classmethod
    def _mutate(cls, user, **data):
        client_mutation_id = _pop_client_mutation_fields(data)

        res = WorkAttendanceService(user).create(data)

        if client_mutation_id and res['success']:
            work_attendance = WorkAttendance.objects.get(id=res['data']['id'])
            WorkAttendanceMutation.object_mutated(
                user, client_mutation_id=client_mutation_id, work_attendance=work_attendance
            )

        return res if not res['success'] else None

    class Input(CreateWorkAttendanceInputType):
        pass


class UpdateWorkAttendanceMutation(BaseHistoryModelUpdateMutationMixin, BaseMutation):
    _mutation_class = "UpdateWorkAttendanceMutation"
    _mutation_module = MODULE_NAME
    _model = WorkAttendance

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_work_attendance_update_perms)

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)

        res = WorkAttendanceService(user).update(data)

        return res if not res['success'] else None

    class Input(UpdateWorkAttendanceInputType):
        pass


class DeleteWorkAttendanceMutation(BaseHistoryModelDeleteMutationMixin, BaseMutation):
    _mutation_class = "DeleteWorkAttendanceMutation"
    _mutation_module = MODULE_NAME
    _model = WorkAttendance

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_work_attendance_delete_perms)

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)

        ids = data.get("ids")
        if not ids:
            return {"success": False, "message": "No IDs to delete", "detail": ""}

        service = WorkAttendanceService(user)
        with transaction.atomic():
            for obj_id in ids:
                res = service.delete({"id": obj_id})
                if not res["success"]:
                    transaction.set_rollback(True)
                    return res

    class Input(OpenIMISMutation.Input):
        ids = graphene.List(graphene.UUID)


def _resolve_location(data):
    """Like social_protection's project mutations, the location is given by its uuid; swap in its id.
    Returns an error payload when the location does not exist."""
    if data.get('location_id') is not None:
        location = Location.objects.filter(uuid__iexact=str(data['location_id']), validity_to__isnull=True).first()
        if not location:
            return {"success": False, "message": "Location not found.", "detail": str(data['location_id'])}
        data['location_id'] = location.id
    return None


def _delete_all(service, data):
    ids = data.get("ids")
    if not ids:
        return {"success": False, "message": "No IDs to delete", "detail": ""}
    with transaction.atomic():
        for obj_id in ids:
            res = service.delete({"id": obj_id})
            if not res["success"]:
                transaction.set_rollback(True)
                return res
    return None


# --- Activity types (catalogue of social_protection Activity) ---

class CreateActivityTypeMutation(BaseHistoryModelCreateMutationMixin, BaseMutation):
    _mutation_class = "CreateActivityTypeMutation"
    _mutation_module = MODULE_NAME
    _model = Activity

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_activity_type_create_perms)

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)
        res = ActivityTypeService(user).create(data)
        return res if not res['success'] else None

    class Input(OpenIMISMutation.Input):
        name = graphene.String(required=True, max_length=255)


class UpdateActivityTypeMutation(BaseHistoryModelUpdateMutationMixin, BaseMutation):
    _mutation_class = "UpdateActivityTypeMutation"
    _mutation_module = MODULE_NAME
    _model = Activity

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_activity_type_update_perms)

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)
        res = ActivityTypeService(user).update(data)
        return res if not res['success'] else None

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)
        name = graphene.String(required=True, max_length=255)


class DeleteActivityTypeMutation(BaseHistoryModelDeleteMutationMixin, BaseMutation):
    _mutation_class = "DeleteActivityTypeMutation"
    _mutation_module = MODULE_NAME
    _model = Activity

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_activity_type_delete_perms)

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)
        return _delete_all(ActivityTypeService(user), data)

    class Input(OpenIMISMutation.Input):
        ids = graphene.List(graphene.UUID)


class RestoreActivityTypeMutation(BaseHistoryModelUpdateMutationMixin, BaseMutation):
    """Undo the deletion of an activity type, e.g. when its name is entered again."""
    _mutation_class = "RestoreActivityTypeMutation"
    _mutation_module = MODULE_NAME
    _model = Activity

    @classmethod
    def _validate_mutation(cls, user, **data):
        # restoring stands in for creating the type again
        _check_perms(user, PublicWorksProgramsConfig.gql_activity_type_create_perms)

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)
        res = ActivityTypeService(user).restore(data)
        return res if not res['success'] else None

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)


# --- Project activities (Programme -> Project -> Activity) ---

class CreateProjectActivityInputType(OpenIMISMutation.Input):
    project_id = graphene.UUID(required=True)
    name = graphene.String(required=True, max_length=255)
    description = graphene.String(required=False, max_length=1024)
    location_id = graphene.UUID(required=False)
    start_date = graphene.Date(required=False)
    end_date = graphene.Date(required=False)
    status = graphene.Field(ProjectActivityStatusEnum, required=False)


class UpdateProjectActivityInputType(OpenIMISMutation.Input):
    id = graphene.UUID(required=True)
    name = graphene.String(required=False, max_length=255)
    description = graphene.String(required=False, max_length=1024)
    location_id = graphene.UUID(required=False)
    start_date = graphene.Date(required=False)
    end_date = graphene.Date(required=False)
    status = graphene.Field(ProjectActivityStatusEnum, required=False)


class CreateProjectActivityMutation(BaseHistoryModelCreateMutationMixin, BaseMutation):
    _mutation_class = "CreateProjectActivityMutation"
    _mutation_module = MODULE_NAME
    _model = ProjectActivity

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_project_activity_create_perms)

    @classmethod
    def _mutate(cls, user, **data):
        client_mutation_id = _pop_client_mutation_fields(data)

        location_error = _resolve_location(data)
        if location_error:
            return location_error

        res = ProjectActivityService(user).create(data)

        if client_mutation_id and res['success']:
            project_activity = ProjectActivity.objects.get(id=res['data']['id'])
            ProjectActivityMutation.object_mutated(
                user, client_mutation_id=client_mutation_id, project_activity=project_activity
            )

        return res if not res['success'] else None

    class Input(CreateProjectActivityInputType):
        pass


class UpdateProjectActivityMutation(BaseHistoryModelUpdateMutationMixin, BaseMutation):
    _mutation_class = "UpdateProjectActivityMutation"
    _mutation_module = MODULE_NAME
    _model = ProjectActivity

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_project_activity_update_perms)

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)
        location_error = _resolve_location(data)
        if location_error:
            return location_error
        res = ProjectActivityService(user).update(data)
        return res if not res['success'] else None

    class Input(UpdateProjectActivityInputType):
        pass


class DeleteProjectActivityMutation(BaseHistoryModelDeleteMutationMixin, BaseMutation):
    _mutation_class = "DeleteProjectActivityMutation"
    _mutation_module = MODULE_NAME
    _model = ProjectActivity

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, PublicWorksProgramsConfig.gql_project_activity_delete_perms)

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)
        return _delete_all(ProjectActivityService(user), data)

    class Input(OpenIMISMutation.Input):
        ids = graphene.List(graphene.UUID)


class _PaySheetStep:
    """
    One step in the life of a pay sheet. Subclasses name the right needed and call the service.
    A mixin, not a mutation: graphene cannot subclass a mutation that already has its Input.
    """
    _mutation_module = MODULE_NAME
    _model = PaySheet
    _perms = None

    @classmethod
    def _validate_mutation(cls, user, **data):
        _check_perms(user, getattr(PublicWorksProgramsConfig, cls._perms))

    @classmethod
    def _mutate(cls, user, **data):
        client_mutation_id = _pop_client_mutation_fields(data)
        res = cls._step(PaySheetService(user), data)
        if client_mutation_id and res['success']:
            sheet = PaySheet.objects.get(id=res['data']['id'])
            PaySheetMutation.object_mutated(user, client_mutation_id=client_mutation_id, pay_sheet=sheet)
        return res if not res['success'] else None

    @classmethod
    def _step(cls, service, data):
        raise NotImplementedError()


class PreparePaySheetMutation(_PaySheetStep, BaseMutation):
    """Work out a project's pay for a period from its attendance, as a draft."""
    _mutation_class = "PreparePaySheetMutation"
    _perms = "gql_pay_sheet_prepare_perms"

    @classmethod
    def _step(cls, service, data):
        return service.prepare(
            data["project_id"], data["period_start"], data["period_end"], data["daily_rate"], data.get("hours_per_day"),
        )

    class Input(OpenIMISMutation.Input):
        project_id = graphene.UUID(required=True)
        period_start = graphene.Date(required=True)
        period_end = graphene.Date(required=True)
        daily_rate = graphene.Decimal(required=True)
        hours_per_day = graphene.Decimal(required=False)


class RecalculatePaySheetMutation(_PaySheetStep, BaseMutation):
    """Work a draft out again, after attendance was corrected."""
    _mutation_class = "RecalculatePaySheetMutation"
    _perms = "gql_pay_sheet_prepare_perms"

    @classmethod
    def _step(cls, service, data):
        return service.recalculate(data["id"])

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)


class SubmitPaySheetMutation(_PaySheetStep, BaseMutation):
    """Send a draft for approval. From here its attendance is locked."""
    _mutation_class = "SubmitPaySheetMutation"
    _perms = "gql_pay_sheet_prepare_perms"

    @classmethod
    def _step(cls, service, data):
        return service.submit(data["id"])

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)


class ApprovePaySheetMutation(_PaySheetStep, BaseMutation):
    _mutation_class = "ApprovePaySheetMutation"
    _perms = "gql_pay_sheet_approve_perms"

    @classmethod
    def _step(cls, service, data):
        return service.approve(data["id"])

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)


class RejectPaySheetMutation(_PaySheetStep, BaseMutation):
    _mutation_class = "RejectPaySheetMutation"
    _perms = "gql_pay_sheet_approve_perms"

    @classmethod
    def _step(cls, service, data):
        return service.reject(data["id"], data.get("reason"))

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)
        reason = graphene.String(required=True, max_length=1024)


class MarkPaySheetPaidMutation(_PaySheetStep, BaseMutation):
    """Record that an approved sheet was paid out, with the payment's reference and date."""
    _mutation_class = "MarkPaySheetPaidMutation"
    _perms = "gql_pay_sheet_pay_perms"

    @classmethod
    def _step(cls, service, data):
        return service.mark_paid(data["id"], data.get("payment_reference"), data.get("paid_at"))

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)
        payment_reference = graphene.String(required=True, max_length=255)
        paid_at = graphene.Date(required=True)


class DeletePaySheetMutation(_PaySheetStep, BaseMutation):
    """Delete a draft or rejected sheet. Its period becomes free for a new sheet."""
    _mutation_class = "DeletePaySheetMutation"
    _perms = "gql_pay_sheet_prepare_perms"

    @classmethod
    def _step(cls, service, data):
        return service.delete(data["id"])

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)


# --- Project implementation and disbursement (kept in Project.json_ext) ---

class SetProjectImplementationMutation(BaseMutation):
    """Saves a project's implementation and disbursement dates and amount into its json_ext. Anyone who may update
    projects can do it; so can the person who created the project, so the create form can save them right after."""
    _mutation_class = "SetProjectImplementationMutation"
    _mutation_module = MODULE_NAME

    @classmethod
    def _validate_mutation(cls, user, **data):
        if isinstance(user, AnonymousUser) or not user.id:
            raise ValidationError("mutation.authentication_required")

    @classmethod
    def _mutate(cls, user, **data):
        _pop_client_mutation_fields(data)
        project = Project.objects.filter(id=data.pop("id"), is_deleted=False).first()
        if not project:
            return {"success": False, "message": "Project not found."}
        may_update = user.has_perms(SocialProtectionConfig.gql_project_update_perms)
        is_creator = user.has_perms(SocialProtectionConfig.gql_project_create_perms) and \
            project.user_created_id == user.id
        if not (may_update or is_creator):
            raise ValidationError("mutation.authentication_required")
        with transaction.atomic():
            project_implementation.save(project, data, user)
        return None

    class Input(OpenIMISMutation.Input):
        id = graphene.UUID(required=True)
        implementation_start_date = graphene.Date(required=False)
        date_reviewed_by_set = graphene.Date(required=False)
        disbursement_type = graphene.String(required=False)
        disbursement_date_received = graphene.Date(required=False)
        disbursement_amount = graphene.Decimal(required=False)
        completion_date = graphene.Date(required=False)
        inauguration_date = graphene.Date(required=False)
