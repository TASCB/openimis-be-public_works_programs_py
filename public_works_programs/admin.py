from django.contrib import admin

from .models import ProjectActivity, WorkAttendance


@admin.register(WorkAttendance)
class WorkAttendanceAdmin(admin.ModelAdmin):
    list_display = ['id', 'project', 'beneficiary', 'work_date', 'status', 'hours_worked', 'is_deleted', 'date_updated']
    list_filter = ['status', 'is_deleted']
    readonly_fields = ['user_created', 'date_created', 'user_updated', 'date_updated', 'version']
    exclude = ['json_ext']
    raw_id_fields = ['project', 'beneficiary', 'activity']

    def save_model(self, request, obj, form, change):
        obj.save(user=request.user)


@admin.register(ProjectActivity)
class ProjectActivityAdmin(admin.ModelAdmin):
    list_display = ['id', 'project', 'name', 'status', 'start_date', 'end_date', 'is_deleted', 'date_updated']
    list_filter = ['status', 'is_deleted']
    search_fields = ['name', 'project__name']
    readonly_fields = ['user_created', 'date_created', 'user_updated', 'date_updated', 'version']
    exclude = ['json_ext']
    raw_id_fields = ['project', 'location']

    def save_model(self, request, obj, form, change):
        obj.save(user=request.user)
