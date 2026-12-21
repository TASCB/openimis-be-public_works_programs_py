import graphene
import graphene_django_optimizer as gql_optimizer
from django.contrib.auth.models import AnonymousUser
from django.db.models import Q

from core.schema import OrderedDjangoFilterConnectionField
from core.services import wait_for_mutation
from public_works_programs.apps import PublicWorksProgramsConfig
from public_works_programs.gql_mutations import (
    SetProjectImplementationMutation,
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
    PreparePaySheetMutation,
    RecalculatePaySheetMutation,
    SubmitPaySheetMutation,
    ApprovePaySheetMutation,
    RejectPaySheetMutation,
    MarkPaySheetPaidMutation,
    DeletePaySheetMutation,
)
from public_works_programs.gql_queries import (
    PaySheetGQLType, PaySheetLineGQLType, ProjectActivityGQLType, WorkAttendanceGQLType,
)
from public_works_programs.models import PaySheet, PaySheetLine, ProjectActivity, WorkAttendance


from .workflow_schema import PwpWorkflowQuery, PwpRegistrationQuery, PwpPlanRegistrationQuery, PwpLocationQuery, ExecutePwp
from .subproject_schema import PwpSubprojectQuery
from .muster_schema import PwpMusterQuery
from .hub_schema import PwpHubQuery
from .cmc_lsp_schema import PwpCmcLspQuery
from .report_schema import PwpReportQuery
from .review_schema import PwpReviewQuery
from .payments_schema import PwpPaymentQuery


class Query(PwpWorkflowQuery, PwpRegistrationQuery, PwpPlanRegistrationQuery, PwpLocationQuery, PwpSubprojectQuery,
            PwpMusterQuery, PwpHubQuery, PwpCmcLspQuery, PwpReportQuery, PwpPaymentQuery, PwpReviewQuery,
            graphene.ObjectType):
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

    pay_sheet = OrderedDjangoFilterConnectionField(
        PaySheetGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        client_mutation_id=graphene.String(),
    )
    pay_sheet_line = OrderedDjangoFilterConnectionField(
        PaySheetLineGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        search=graphene.String(description="Part of the worker's first or last name"),
    )

    def resolve_pay_sheet(self, info, **kwargs):
        Query._check_permissions(info.context.user, PublicWorksProgramsConfig.gql_pay_sheet_search_perms)

        filters = []
        client_mutation_id = kwargs.get("client_mutation_id", None)
        if client_mutation_id:
            wait_for_mutation(client_mutation_id)
            filters.append(Q(mutations__mutation__client_mutation_id=client_mutation_id))

        return gql_optimizer.query(PaySheet.objects.filter(*filters), info)

    def resolve_pay_sheet_line(self, info, **kwargs):
        Query._check_permissions(info.context.user, PublicWorksProgramsConfig.gql_pay_sheet_search_perms)

        query = PaySheetLine.objects.filter(pay_sheet__is_deleted=False)
        for term in (kwargs.get("search") or "").split():
            query = query.filter(
                Q(beneficiary__individual__first_name__icontains=term)
                | Q(beneficiary__individual__last_name__icontains=term)
            )
        return gql_optimizer.query(query, info)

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

    execute_pwp = ExecutePwp.Field()
    create_work_attendance = CreateWorkAttendanceMutation.Field()
    update_work_attendance = UpdateWorkAttendanceMutation.Field()
    delete_work_attendance = DeleteWorkAttendanceMutation.Field()

    prepare_pay_sheet = PreparePaySheetMutation.Field()
    recalculate_pay_sheet = RecalculatePaySheetMutation.Field()
    submit_pay_sheet = SubmitPaySheetMutation.Field()
    approve_pay_sheet = ApprovePaySheetMutation.Field()
    reject_pay_sheet = RejectPaySheetMutation.Field()
    mark_pay_sheet_paid = MarkPaySheetPaidMutation.Field()
    delete_pay_sheet = DeletePaySheetMutation.Field()
    set_project_implementation = SetProjectImplementationMutation.Field()
