from core.services import BaseService
from core.signals import register_service_signal
from public_works_programs.models import WorkAttendance
from public_works_programs.validation import WorkAttendanceValidation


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
