"""Read side of the Reports page (SRS RPT-01 to RPT-11, FR 3.1.3, 3.1.15, 3.1.16)."""
import graphene
from graphene.types.generic import GenericScalar

from . import reports
from .workflow import require


class PwpReportQuery(graphene.ObjectType):
    pwp_reports = GenericScalar(description="The CS-PW reports this user can run, with their SRS references.")
    pwp_report = GenericScalar(code=graphene.String(required=True), filters=GenericScalar(),
                               description="One report: columns, rows, totals and an optional summary. Filters: "
                                           "programme_id, location_id, sector_id, year, month, outcome, spd_id.")

    def resolve_pwp_reports(self, info):
        require(info.context.user, "gql_pwp_report_perms")
        return {"reports": reports.catalogue(info.context.user)}

    def resolve_pwp_report(self, info, code, filters=None):
        user = info.context.user
        require(user, "gql_pwp_report_perms")
        return reports.run(user, code, filters or {})
