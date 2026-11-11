import graphene
import graphene_django_optimizer as gql_optimizer
from django.contrib.auth.models import AnonymousUser
from django.db.models import Q

from core.schema import OrderedDjangoFilterConnectionField
from core.services import wait_for_mutation
from public_works_programs.apps import PublicWorksProgramsConfig
from public_works_programs.gql_mutations import (
    CreateActivityTypeMutation,
    UpdateActivityTypeMutation,
    DeleteActivityTypeMutation,
    RestoreActivityTypeMutation,
    CreateProjectActivityMutation,
    UpdateProjectActivityMutation,
    DeleteProjectActivityMutation,
    CreateWorkAttendanceMutation,
    UpdateWorkAttendanceMutation,
    DeleteWorkAttendanceMutation,
)
from public_works_programs.gql_queries import ProjectActivityGQLType, WorkAttendanceGQLType
from public_works_programs.models import ProjectActivity, WorkAttendance


class Query(graphene.ObjectType):
    work_attendance = OrderedDjangoFilterConnectionField(
        WorkAttendanceGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        client_mutation_id=graphene.String(),
    )

    project_activity = OrderedDjangoFilterConnectionField(
        ProjectActivityGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        client_mutation_id=graphene.String(),
    )

    def resolve_project_activity(self, info, **kwargs):
        Query._check_permissions(info.context.user, PublicWorksProgramsConfig.gql_project_activity_search_perms)

        filters = []
        client_mutation_id = kwargs.get("client_mutation_id", None)
        if client_mutation_id:
            wait_for_mutation(client_mutation_id)
            filters.append(Q(mutations__mutation__client_mutation_id=client_mutation_id))

        return gql_optimizer.query(ProjectActivity.objects.filter(*filters), info)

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
    create_activity_type = CreateActivityTypeMutation.Field()
    update_activity_type = UpdateActivityTypeMutation.Field()
    delete_activity_type = DeleteActivityTypeMutation.Field()
    restore_activity_type = RestoreActivityTypeMutation.Field()

    create_project_activity = CreateProjectActivityMutation.Field()
    update_project_activity = UpdateProjectActivityMutation.Field()
    delete_project_activity = DeleteProjectActivityMutation.Field()

    create_work_attendance = CreateWorkAttendanceMutation.Field()
    update_work_attendance = UpdateWorkAttendanceMutation.Field()
    delete_work_attendance = DeleteWorkAttendanceMutation.Field()
