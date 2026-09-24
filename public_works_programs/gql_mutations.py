import graphene
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import transaction

from core.gql.gql_mutations.base_mutation import BaseHistoryModelCreateMutationMixin, BaseMutation, \
    BaseHistoryModelUpdateMutationMixin, BaseHistoryModelDeleteMutationMixin
from core.schema import OpenIMISMutation
from public_works_programs.apps import MODULE_NAME, PublicWorksProgramsConfig
from public_works_programs.models import WorkAttendance, WorkAttendanceMutation, WorkAttendanceStatus
from public_works_programs.services import WorkAttendanceService


class WorkAttendanceStatusEnum(graphene.Enum):
    PRESENT = WorkAttendanceStatus.PRESENT
    ABSENT = WorkAttendanceStatus.ABSENT
    EXCUSED = WorkAttendanceStatus.EXCUSED


def _check_perms(user, perms):
    if isinstance(user, AnonymousUser) or not user.has_perms(perms):
        raise ValidationError("mutation.authentication_required")


def _pop_client_mutation_fields(data):
    data.pop("client_mutation_label", None)
    return data.pop("client_mutation_id", None)


class CreateWorkAttendanceInputType(OpenIMISMutation.Input):
    project_id = graphene.UUID(required=True)
    beneficiary_id = graphene.UUID(required=True)
    work_date = graphene.Date(required=True)
    status = graphene.Field(WorkAttendanceStatusEnum, required=False)
    hours_worked = graphene.Decimal(required=False)
    remarks = graphene.String(required=False, max_length=1024)


class UpdateWorkAttendanceInputType(OpenIMISMutation.Input):
    id = graphene.UUID(required=True)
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
