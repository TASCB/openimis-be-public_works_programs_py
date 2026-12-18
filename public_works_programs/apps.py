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
    "gql_activity_type_create_perms": ["215015"],
    "gql_activity_type_update_perms": ["215016"],
    "gql_activity_type_delete_perms": ["215017"],
    # Activities carried out within a project (Programme -> Project -> Activity)
    "gql_project_activity_search_perms": ["215021"],
    "gql_project_activity_create_perms": ["215022"],
    "gql_project_activity_update_perms": ["215023"],
    "gql_project_activity_delete_perms": ["215024"],
    # Where the work is done: "today" and "in the future" are judged in this time zone, not the server's
    "time_zone": "Africa/Dar_es_Salaam",
    # Cash-for-work pay sheets, worked out from attendance
    "gql_pay_sheet_search_perms": ["215031"],
    "gql_pay_sheet_prepare_perms": ["215032"],  # prepare, recalculate, submit, delete
    "gql_pay_sheet_approve_perms": ["215033"],  # approve, reject
    "gql_pay_sheet_pay_perms": ["215034"],  # mark as paid
    # Maker-checker: whoever prepared a pay sheet may not approve it
    "pay_sheet_approver_must_differ": True,
    # A present day with hours recorded is paid as hours / this many hours
    "pay_sheet_default_hours_per_day": 8,
    # Activities can only be added to / changed on projects in one of these statuses
    "project_activity_editable_project_statuses": ["PREPARATION", "IN_PROGRESS"],
    "gql_pwp_programme_manage_perms": ["215005"],
    "gql_pwp_capture_perms": ["215006"],
    "gql_pwp_paa_approve_perms": ["215010"],
    "gql_pwp_tmu_approve_perms": ["215011"],
    "gql_pwp_payroll_perms": ["215012"],
    "gql_pwp_settings_manage_perms": ["215013"],
    # Sectors, maker-checker: settings managers propose (215013), another user approves or returns
    "gql_pwp_sector_approve_perms": ["215009"],
    # Programme operating locations, maker-checker: one user proposes, another approves or returns
    "gql_pwp_location_submit_perms": ["215007"],
    "gql_pwp_location_approve_perms": ["215008"],
    # Subprojects (SRS FR 3.1.6-3.1.8): each its own right, so a role can be given any one of them
    "gql_pwp_spd_search_perms": ["215040"],  # see the subproject list and open a subproject
    "gql_pwp_spd_capture_perms": ["215041"],  # capture a new subproject data sheet (and discard a draft)
    "gql_pwp_spd_update_perms": ["215042"],  # edit a data sheet that is in review or returned, and resubmit it
    # CMCs and LSPs (SRS FR 3.1.5, 3.1.9): seeing their lists and registering them are separate rights
    "gql_pwp_cmc_search_perms": ["215043"],
    "gql_pwp_cmc_register_perms": ["215044"],  # register, edit, send for review, reopen a committee
    "gql_pwp_lsp_search_perms": ["215045"],
    "gql_pwp_lsp_register_perms": ["215046"],  # register, edit, deactivate, assign to and end on subprojects
    # Paying the payroll (SRS FR 3.1.14-3.1.19): PAA review of the payroll share and of the electronic payment list
    # use 215010; the electronic list's second step, PAA approval, has its own right; TMU records the payments made
    # outside the electronic lists (committee members, service providers, households without an account)
    "gql_pwp_epayment_approve_perms": ["215047"],
    "gql_pwp_payment_record_perms": ["215048"],
    # Reconciliation (SRS FR 3.1.20, 3.1.21): seeing it (the payroll's reconciliation and the subproject payment
    # reconciliation report), and recording unpaid and underpaid cases; their review is the PWP_PAYMENT_CASE_APPROVAL
    # flow (PAA 215010, then TMU 215011, by default)
    "gql_pwp_reconciliation_perms": ["215049"],
    "gql_pwp_payment_case_perms": ["215050"],
    # why a payee was not paid, or paid less: [code, label]; codes already used on recorded cases must stay
    "pwp_payment_case_reasons": [
        ["ABSENT", "Payee absent at payment"],
        ["DECEASED", "Payee deceased"],
        ["NOT_FOUND", "Payee not found"],
        ["REFUSED", "Payment refused"],
        ["WRONG_ACCOUNT", "Wrong or closed account"],
        ["INSUFFICIENT_FUNDS", "Not enough funds at the pay point"],
        ["PROVIDER_SHORT", "Provider paid less than due"],
        ["WRONG_AMOUNT", "Wrong amount paid"],
        ["OTHER", "Other (explain)"],
    ],
    # LSP accounts: record beneficiary attendance, only on the subprojects the LSP is assigned to
    "gql_pwp_lsp_capture_perms": ["215014"],
    # Subproject progress (SRS FR 3.1.22-3.1.24): photos and data sheet updates (PSSNC, PSSNA, TMO)
    "gql_pwp_progress_perms": ["215019"],
    # Completion reports (FR 3.1.25): prepared by the PAA, reviewed on the PWP_COMPLETION_APPROVAL flow
    "gql_pwp_completion_perms": ["215020"],
    # Completion certificates (FR 3.1.26): issued, printed and cancelled by TMU
    "gql_pwp_certificate_perms": ["215025"],
    # CS-PW reports and their Excel export (RPT-01 to RPT-11): by default whoever may search PWP records
    "gql_pwp_report_perms": ["215001"],
    # Photo checkpoints: a baseline before work, then one every `photo_interval_days` over `photo_period_days`
    "photo_interval_days": 10,
    "photo_period_days": 60,
    "photo_max_bytes": 10485760,
    # a muster roll cannot be submitted before the subproject has a baseline photo
    "baseline_photo_required": True,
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
    time_zone = None
    gql_pay_sheet_search_perms = None
    gql_pay_sheet_prepare_perms = None
    gql_pay_sheet_approve_perms = None
    gql_pay_sheet_pay_perms = None
    pay_sheet_approver_must_differ = None
    pay_sheet_default_hours_per_day = None
    project_activity_editable_project_statuses = None
    work_attendance_allowed_project_statuses = None
    gql_pwp_programme_manage_perms = None
    gql_pwp_capture_perms = None
    gql_pwp_paa_approve_perms = None
    gql_pwp_tmu_approve_perms = None
    gql_pwp_payroll_perms = None
    gql_pwp_settings_manage_perms = None
    gql_pwp_sector_approve_perms = None
    gql_pwp_location_submit_perms = None
    gql_pwp_location_approve_perms = None
    gql_pwp_spd_search_perms = None
    gql_pwp_spd_capture_perms = None
    gql_pwp_spd_update_perms = None
    gql_pwp_cmc_search_perms = None
    gql_pwp_cmc_register_perms = None
    gql_pwp_lsp_search_perms = None
    gql_pwp_lsp_register_perms = None
    gql_pwp_epayment_approve_perms = None
    gql_pwp_payment_record_perms = None
    gql_pwp_reconciliation_perms = None
    gql_pwp_payment_case_perms = None
    pwp_payment_case_reasons = None
    gql_pwp_lsp_capture_perms = None
    gql_pwp_progress_perms = None
    gql_pwp_completion_perms = None
    gql_pwp_certificate_perms = None
    gql_pwp_report_perms = None
    photo_interval_days = None
    photo_period_days = None
    photo_max_bytes = None
    baseline_photo_required = None

    def ready(self):
        from core.models import ModuleConfiguration

        cfg = ModuleConfiguration.get_or_default(self.name, DEFAULT_CONFIG)
        # A stored configuration written before a setting existed must not switch that setting off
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
