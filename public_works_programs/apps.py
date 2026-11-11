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
    # Catalogue of activity types (social_protection Activity) that projects are classified with.
    # Searching it uses social_protection's own `activity` query and right (208001).
    "gql_activity_type_create_perms": ["215012"],
    "gql_activity_type_update_perms": ["215013"],
    "gql_activity_type_delete_perms": ["215014"],
    # Activities carried out within a project (Programme -> Project -> Activity)
    "gql_project_activity_search_perms": ["215021"],
    "gql_project_activity_create_perms": ["215022"],
    "gql_project_activity_update_perms": ["215023"],
    "gql_project_activity_delete_perms": ["215024"],
    # Activities can only be added to / changed on projects in one of these statuses
    "project_activity_editable_project_statuses": ["PREPARATION", "IN_PROGRESS"],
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
    gql_activity_type_create_perms = None
    gql_activity_type_update_perms = None
    gql_activity_type_delete_perms = None
    gql_project_activity_search_perms = None
    gql_project_activity_create_perms = None
    gql_project_activity_update_perms = None
    gql_project_activity_delete_perms = None
    project_activity_editable_project_statuses = None
    work_attendance_allowed_project_statuses = None

    def ready(self):
        from core.models import ModuleConfiguration

        cfg = ModuleConfiguration.get_or_default(self.name, DEFAULT_CONFIG)
        self.__load_config(cfg)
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
