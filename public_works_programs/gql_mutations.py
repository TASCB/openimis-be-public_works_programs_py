import graphene
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import transaction

from core.gql.gql_mutations.base_mutation import BaseHistoryModelCreateMutationMixin, BaseMutation, \
    BaseHistoryModelUpdateMutationMixin, BaseHistoryModelDeleteMutationMixin
from core.schema import OpenIMISMutation
from public_works_programs.apps import MODULE_NAME, PublicWorksProgramsConfig
from public_works_programs.models import (
    ProjectActivity, ProjectActivityMutation, ProjectActivityStatus,
    WorkAttendance, WorkAttendanceMutation, WorkAttendanceStatus,
)
from public_works_programs.services import ActivityTypeService, ProjectActivityService, WorkAttendanceService
from location.models import Location
from social_protection.models import Activity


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
