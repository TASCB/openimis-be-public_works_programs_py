from django.contrib import admin

from .models import WorkAttendance


@admin.register(WorkAttendance)
class WorkAttendanceAdmin(admin.ModelAdmin):
    list_display = ['id', 'project', 'beneficiary', 'work_date', 'status', 'hours_worked', 'is_deleted', 'date_updated']
    list_filter = ['status', 'is_deleted']
    readonly_fields = ['user_created', 'date_created', 'user_updated', 'date_updated', 'version']
    exclude = ['json_ext']
    raw_id_fields = ['project', 'beneficiary']

    def save_model(self, request, obj, form, change):
        obj.save(user=request.user)
