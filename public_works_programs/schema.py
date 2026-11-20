import graphene
import graphene_django_optimizer as gql_optimizer
from django.contrib.auth.models import AnonymousUser
from django.db.models import Q

from core.schema import OrderedDjangoFilterConnectionField
from core.services import wait_for_mutation
from public_works_programs.apps import PublicWorksProgramsConfig
from public_works_programs.gql_mutations import (
    CreateWorkAttendanceMutation,
    UpdateWorkAttendanceMutation,
    DeleteWorkAttendanceMutation,
)
from public_works_programs.gql_queries import WorkAttendanceGQLType
from public_works_programs.models import WorkAttendance


from .workflow_schema import PwpWorkflowQuery, ExecutePwp


class Query(PwpWorkflowQuery, graphene.ObjectType):
    work_attendance = OrderedDjangoFilterConnectionField(
        WorkAttendanceGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        client_mutation_id=graphene.String(),
    )

    def resolve_work_attendance(self, info, **kwargs):
        Query._check_permissions(info.context.user, PublicWorksProgramsConfig.gql_work_attendance_search_perms)

        filters = []
        client_mutation_id = kwargs.get("client_mutation_id", None)
        if client_mutation_id:
            wait_for_mutation(client_mutation_id)
            filters.append(Q(mutations__mutation__client_mutation_id=client_mutation_id))

        query = WorkAttendance.get_queryset(WorkAttendance.objects.filter(*filters), info.context.user)
        return gql_optimizer.query(query, info)

    @staticmethod
    def _check_permissions(user, permission):
        if type(user) is AnonymousUser or not user.id or not user.has_perms(permission):
            raise PermissionError("Unauthorized")


class Mutation(graphene.ObjectType):
    execute_pwp = ExecutePwp.Field()
    create_work_attendance = CreateWorkAttendanceMutation.Field()
    update_work_attendance = UpdateWorkAttendanceMutation.Field()
    delete_work_attendance = DeleteWorkAttendanceMutation.Field()
