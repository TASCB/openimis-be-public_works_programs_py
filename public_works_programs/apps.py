import json
import logging

from django.apps import AppConfig
from django.db.models.signals import post_save

logger = logging.getLogger(__name__)

MODULE_NAME = 'public_works_programs'

DEFAULT_CONFIG = {
    "gql_work_attendance_search_perms": ["215001"],
    "gql_work_attendance_create_perms": ["215002"],
    "gql_work_attendance_update_perms": ["215003"],
    "gql_work_attendance_delete_perms": ["215004"],
    "gql_pwp_programme_manage_perms": ["215005"],
    "gql_pwp_capture_perms": ["215006"],
    "gql_pwp_paa_approve_perms": ["215010"],
    "gql_pwp_tmu_approve_perms": ["215011"],
    "gql_pwp_payroll_perms": ["215012"],
    "gql_pwp_settings_manage_perms": ["215013"],
    # Attendance can only be recorded against projects in one of these statuses
    "work_attendance_allowed_project_statuses": ["IN_PROGRESS"],
}


class PublicWorksProgramsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = MODULE_NAME
    verbose_name = 'Public Works Programs'

    gql_work_attendance_search_perms = None
    gql_work_attendance_create_perms = None
    gql_work_attendance_update_perms = None
    gql_work_attendance_delete_perms = None
    work_attendance_allowed_project_statuses = None
    gql_pwp_programme_manage_perms = None
    gql_pwp_capture_perms = None
    gql_pwp_paa_approve_perms = None
    gql_pwp_tmu_approve_perms = None
    gql_pwp_payroll_perms = None
    gql_pwp_settings_manage_perms = None

    def ready(self):
        from core.models import ModuleConfiguration

        cfg = ModuleConfiguration.get_or_default(self.name, DEFAULT_CONFIG)
        self.__load_config({**DEFAULT_CONFIG, **cfg})
        post_save.connect(self._reload_module_config, sender=ModuleConfiguration, weak=False)

    def _reload_module_config(self, sender, instance, **kwargs):
        if instance.module == self.name and instance.layer == 'be':
            self.__load_config({**DEFAULT_CONFIG, **json.loads(instance.config)})
            logger.info(f"Reloaded app configs for {self.name} module")

    @classmethod
    def __load_config(cls, cfg):
        """
        Load all config fields that match current AppConfig class fields, all custom fields have to be loaded separately
        """
        for field in cfg:
            if hasattr(PublicWorksProgramsConfig, field):
                setattr(PublicWorksProgramsConfig, field, cfg[field])
