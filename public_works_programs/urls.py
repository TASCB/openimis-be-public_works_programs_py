# Required: openIMIS mounts `<module>.urls` for every module listed in openimis.json (under /api/<module>/).
from django.urls import path

from .views import report_xlsx, spd_photo

urlpatterns = [
    path("photos/<uuid:photo_id>/", spd_photo, name="pwp_spd_photo"),
    path("reports/<str:code>/xlsx/", report_xlsx, name="pwp_report_xlsx"),
]
