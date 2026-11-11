import graphene
from graphene_django import DjangoObjectType

from core import ExtendedConnection
from public_works_programs.models import ProjectActivity, WorkAttendance


class ProjectActivityGQLType(DjangoObjectType):
    uuid = graphene.String(source='uuid')
    work_attendance_count = graphene.Int(description="Active attendance records linked to this activity")

    class Meta:
        model = ProjectActivity
        interfaces = (graphene.relay.Node,)
        filter_fields = {
            "id": ["exact"],
            "project__id": ["exact"],
            "project__name": ["iexact", "istartswith", "icontains"],
            "project__benefit_plan__id": ["exact"],
            "name": ["iexact", "istartswith", "icontains"],
            "status": ["exact"],
            "location__id": ["exact"],
            "start_date": ["exact", "lt", "lte", "gt", "gte"],
            "end_date": ["exact", "lt", "lte", "gt", "gte"],
            "date_created": ["exact", "lt", "lte", "gt", "gte"],
            "date_updated": ["exact", "lt", "lte", "gt", "gte"],
            "is_deleted": ["exact"],
            "version": ["exact"],
        }
        connection_class = ExtendedConnection

    def resolve_work_attendance_count(self, info):
        return self.work_attendances.filter(is_deleted=False).count()


class WorkAttendanceGQLType(DjangoObjectType):
    uuid = graphene.String(source='uuid')

    class Meta:
        model = WorkAttendance
        interfaces = (graphene.relay.Node,)
        filter_fields = {
            "id": ["exact"],
            "project__id": ["exact"],
            "activity__id": ["exact"],
            "beneficiary__id": ["exact"],
            "beneficiary__individual__first_name": ["iexact", "istartswith", "icontains"],
            "beneficiary__individual__last_name": ["iexact", "istartswith", "icontains"],
            "work_date": ["exact", "lt", "lte", "gt", "gte"],
            "status": ["exact"],
            "hours_worked": ["exact", "lt", "lte", "gt", "gte"],
            "date_created": ["exact", "lt", "lte", "gt", "gte"],
            "date_updated": ["exact", "lt", "lte", "gt", "gte"],
            "is_deleted": ["exact"],
            "version": ["exact"],
        }
        connection_class = ExtendedConnection
