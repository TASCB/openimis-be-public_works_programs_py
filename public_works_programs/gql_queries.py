import graphene
from graphene_django import DjangoObjectType

from core import ExtendedConnection
from public_works_programs.models import WorkAttendance


class WorkAttendanceGQLType(DjangoObjectType):
    uuid = graphene.String(source='uuid')

    class Meta:
        model = WorkAttendance
        interfaces = (graphene.relay.Node,)
        filter_fields = {
            "id": ["exact"],
            "project__id": ["exact"],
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
