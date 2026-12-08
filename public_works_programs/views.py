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
