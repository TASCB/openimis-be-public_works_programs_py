"""REST endpoints of the PWP module."""
from django.http import FileResponse, Http404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from .apps import PublicWorksProgramsConfig as Config

# who may see a subproject's photos: whoever reports its progress or completion, issues its certificate or reviews it
PHOTO_VIEWERS = ("gql_pwp_progress_perms", "gql_pwp_completion_perms", "gql_pwp_certificate_perms",
                 "gql_work_attendance_search_perms")


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def spd_photo(request, photo_id):
    from django.core.files.storage import default_storage
    from .workflow import scoped
    from .workflow_models import PwpSpdPhoto
    user = request.user
    if not any(user.has_perms(getattr(Config, key) or []) for key in PHOTO_VIEWERS):
        raise Http404()
    photo = scoped(PwpSpdPhoto.objects.filter(is_deleted=False), user, "spd__location").filter(pk=photo_id).first()
    if photo is None or not default_storage.exists(photo.file_path):
        raise Http404()
    response = FileResponse(default_storage.open(photo.file_path, "rb"), content_type=photo.mime_type)
    response["Content-Disposition"] = f'inline; filename="{photo.pk}.{photo.file_path.rsplit(".", 1)[-1]}"'
    response["Cache-Control"] = "private, max-age=3600"
    return response


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def spd_attachment(request, spd_id, attachment_id):
    """A supporting document of a subproject data sheet, for whoever may see the subproject."""
    from django.core.files.storage import default_storage
    from . import spd_attachments
    from .workflow import scoped
    from .workflow_models import PwpSpd
    user = request.user
    if not user.has_perms(Config.gql_work_attendance_search_perms or []):
        raise Http404()
    spd = scoped(PwpSpd.objects.all(), user).filter(pk=spd_id).first()
    row = spd_attachments.find(spd, attachment_id) if spd else None
    if row is None or not default_storage.exists(row["file_path"]):
        raise Http404()
    response = FileResponse(default_storage.open(row["file_path"], "rb"), content_type=row["mime_type"],
                            as_attachment=row["mime_type"] not in ("image/jpeg", "image/png", "application/pdf"),
                            filename=row["file_name"])
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, max-age=3600"
    return response


REPORT_FILTERS = ("programme_id", "location_id", "sector_id", "year", "month", "outcome", "spd_id")


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def report_xlsx(request, code):
    """A report as an Excel workbook: the rows, then the totals, and the summary on a second sheet."""
    import io
    from decimal import Decimal, InvalidOperation
    from django.core.exceptions import ValidationError
    from django.http import HttpResponse, JsonResponse
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    from . import reports

    user = request.user
    if not user.has_perms(Config.gql_pwp_report_perms or []):
        raise Http404()
    filters = {key: request.GET.get(key) for key in REPORT_FILTERS if request.GET.get(key)}
    try:
        report = reports.run(user, code, filters)
    except ValidationError as error:
        return JsonResponse({"error": " ".join(error.messages)}, status=400)

    def value(column, raw):
        if raw in (None, ""):
            return None
        if column["type"] in ("number", "money"):
            try:
                number = Decimal(str(raw))
                return int(number) if column["type"] == "number" and number == number.to_integral() else float(number)
            except (InvalidOperation, ValueError):
                return raw
        return raw

    def sheet(ws, title, columns, rows, totals=None):
        ws.append([title])
        ws["A1"].font = Font(bold=True, size=13)
        ws.append([f"{report['srs']} · " + ", ".join(f"{k}={v}" for k, v in report["filters"].items())])
        ws.append([])
        ws.append([c["label"] for c in columns])
        for cell in ws[4]:
            cell.font = Font(bold=True)
        for row in rows:
            ws.append([value(c, row.get(c["key"])) for c in columns])
        if totals:
            ws.append([])
            for key, total in totals.items():
                ws.append([key.replace("_", " ").capitalize(), total if not isinstance(total, str) else
                           value({"type": "money"}, total)])
        for index, column in enumerate(columns, start=1):
            ws.column_dimensions[get_column_letter(index)].width = 14 if column["type"] != "text" else 24
        ws.freeze_panes = "A5"

    book = Workbook()
    sheet(book.active, report["title"], report["columns"], report["rows"], report["totals"])
    book.active.title = code[:31]
    if report.get("summary"):
        summary = report["summary"]
        sheet(book.create_sheet(summary["title"][:31]), f"{report['title']}: {summary['title']}", summary["columns"],
              summary["rows"])
    buffer = io.BytesIO()
    book.save(buffer)
    name = f"pwp-{code.lower()}" + (f"-{filters['year']}-{int(filters['month']):02d}" if filters.get("month") else "")
    response = HttpResponse(buffer.getvalue(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    return response
