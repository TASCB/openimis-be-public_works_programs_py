import graphene
from graphene_django import DjangoObjectType

from core import ExtendedConnection
from public_works_programs.models import PaySheet, PaySheetLine, ProjectActivity, WorkAttendance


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


def _person_name(user):
    """A core User's name for display: the person's names when known, else the login name."""
    if user is None:
        return None
    i_user = getattr(user, "i_user", None)
    name = " ".join(filter(None, [getattr(i_user, "other_names", None), getattr(i_user, "last_name", None)]))
    return name or user.username


class PaySheetGQLType(DjangoObjectType):
    uuid = graphene.String(source='uuid')
    prepared_by_name = graphene.String()
    prepared_by_me = graphene.Boolean(description="True when the user asking prepared this sheet, so may not approve it")
    approved_by_name = graphene.String()

    class Meta:
        model = PaySheet
        interfaces = (graphene.relay.Node,)
        exclude = ("lines", "approved_by", "user_created", "user_updated", "mutations")
        filter_fields = {
            "id": ["exact"],
            "project__id": ["exact"],
            "project__name": ["icontains"],
            "project__benefit_plan__id": ["exact"],
            "status": ["exact", "in"],
            "period_start": ["exact", "lt", "lte", "gt", "gte"],
            "period_end": ["exact", "lt", "lte", "gt", "gte"],
            "date_created": ["exact", "lt", "lte", "gt", "gte"],
            "is_deleted": ["exact"],
        }
        connection_class = ExtendedConnection

    def resolve_prepared_by_name(self, info):
        return _person_name(self.user_created)

    def resolve_prepared_by_me(self, info):
        return self.user_created_id == info.context.user.id

    def resolve_approved_by_name(self, info):
        return _person_name(self.approved_by)


class PaySheetLineGQLType(DjangoObjectType):
    capped = graphene.Boolean(description="True when fewer days are paid than worked, because of the working-days limit")

    class Meta:
        model = PaySheetLine
        interfaces = (graphene.relay.Node,)
        filter_fields = {
            "id": ["exact"],
            "pay_sheet__id": ["exact"],
            "beneficiary__id": ["exact"],
        }
        connection_class = ExtendedConnection

    def resolve_capped(self, info):
        return self.days_paid < self.days_worked
