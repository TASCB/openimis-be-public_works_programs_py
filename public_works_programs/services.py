from django.db import transaction

from core.services import BaseService
from core.services.utils import output_exception
from core.signals import register_service_signal
from public_works_programs.models import ProjectActivity, WorkAttendance
from public_works_programs.validation import (
    ActivityTypeValidation,
    ProjectActivityValidation,
    WorkAttendanceValidation,
)
from social_protection.models import Activity


def _strip_name(obj_data):
    if isinstance(obj_data.get('name'), str):
        obj_data['name'] = obj_data['name'].strip()
    return obj_data


class WorkAttendanceService(BaseService):
    OBJECT_TYPE = WorkAttendance

    def __init__(self, user, validation_class=WorkAttendanceValidation):
        super().__init__(user, validation_class)

    @register_service_signal("work_attendance_service.create")
    def create(self, obj_data):
        return super().create(obj_data)

    @register_service_signal("work_attendance_service.update")
    def update(self, obj_data):
        return super().update(obj_data)

    @register_service_signal("work_attendance_service.delete")
    def delete(self, obj_data):
        return super().delete(obj_data)


class ActivityTypeService(BaseService):
    """Manages the catalogue of activity types (social_protection Activity) that projects pick from."""
    OBJECT_TYPE = Activity

    def __init__(self, user, validation_class=ActivityTypeValidation):
        super().__init__(user, validation_class)

    def _base_payload_adjust(self, obj_data):
        return _strip_name(obj_data)

    @register_service_signal("activity_type_service.create")
    def create(self, obj_data):
        return super().create(obj_data)

    @register_service_signal("activity_type_service.update")
    def update(self, obj_data):
        return super().update(obj_data)

    @register_service_signal("activity_type_service.delete")
    def delete(self, obj_data):
        return super().delete(obj_data)

    @register_service_signal("activity_type_service.restore")
    def restore(self, obj_data):
        """Bring back a deleted activity type, keeping its id, name and history."""
        try:
            with transaction.atomic():
                self.validation_class.validate_restore(self.user, **obj_data)
                activity_type = Activity.objects.get(id=obj_data["id"])
                activity_type.is_deleted = False
                return self.save_instance(activity_type)
        except Exception as exc:
            return output_exception(model_name=self.OBJECT_TYPE.__name__, method="restore", exception=exc)


class ProjectActivityService(BaseService):
    OBJECT_TYPE = ProjectActivity

    def __init__(self, user, validation_class=ProjectActivityValidation):
        super().__init__(user, validation_class)

    def _base_payload_adjust(self, obj_data):
        return _strip_name(obj_data)

    def _adjust_update_payload(self, payload_data):
        # an activity stays in the project it was created in
        payload_data.pop('project_id', None)
        payload_data.pop('project', None)
        return super()._adjust_update_payload(payload_data)

    @register_service_signal("project_activity_service.create")
    def create(self, obj_data):
        return super().create(obj_data)

    @register_service_signal("project_activity_service.update")
    def update(self, obj_data):
        return super().update(obj_data)

    @register_service_signal("project_activity_service.delete")
    def delete(self, obj_data):
        return super().delete(obj_data)
