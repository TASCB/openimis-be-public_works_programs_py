"""The Public Works hub: what waits for the signed-in user, and where the work stands, in their area."""
import graphene
from django.db.models import Count
from graphene.types.generic import GenericScalar

from .apps import PublicWorksProgramsConfig as Config
from . import approvals
from .workflow import require, scoped, today
from .workflow_models import (PwpCmc, PwpDailyAttendance, PwpLocationChange, PwpMuster,
                              PwpParticipantList, PwpProgramme, PwpSectorChange, PwpSpd, PwpWageSettings,
                              PwpWorkingDaySettings)


class PwpHubQuery(graphene.ObjectType):
    pwp_hub = GenericScalar(description="Counts for the Public Works hub: the user's to-do list (reviews waiting for "
                                        "their right, returned work, programmes missing settings, proposals to "
                                        "check) and subprojects and muster rolls by stage.")

    def resolve_pwp_hub(self, info):
        user = info.context.user
        require(user, "gql_work_attendance_search_perms")
        rights = {name: user.has_perms(getattr(Config, key)) for name, key in {
            "capture": "gql_pwp_capture_perms", "paa": "gql_pwp_paa_approve_perms", "tmu": "gql_pwp_tmu_approve_perms",
            "payroll": "gql_pwp_payroll_perms", "settings": "gql_pwp_settings_manage_perms",
            "sectors": "gql_pwp_sector_approve_perms", "locations": "gql_pwp_location_approve_perms",
            "progress": "gql_pwp_progress_perms", "completion": "gql_pwp_completion_perms",
            "certificate": "gql_pwp_certificate_perms", "record": "gql_pwp_payment_record_perms"}.items()}
        spds = scoped(PwpSpd.objects.filter(programme__is_active=True), user)
        lists = PwpParticipantList.objects.filter(spd__in=spds)
        musters = scoped(PwpMuster.objects.filter(spd__programme__is_active=True), user, "spd__location")
        by_spd = dict(spds.values("status").annotate(n=Count("pk")).values_list("status", "n"))
        by_list = dict(lists.values("status").annotate(n=Count("pk")).values_list("status", "n"))
        by_muster = dict(musters.values("status").annotate(n=Count("pk")).values_list("status", "n"))
        approved = spds.filter(status="APPROVED")
        to_register = approved.exclude(participant_list__status__in=[
            PwpParticipantList.IN_REVIEW, PwpParticipantList.APPROVED]).count()
        awaiting_payroll = musters.filter(status="APPROVED", payroll__isnull=True).count()

        todo = []

        def add(key, count, label, link, right=True):
            if right and count:
                todo.append({"key": key, "count": count, "label": label, "link": link})

        # what waits for this user: records whose current approval step they may sign
        mine = approvals.pending_counts(user)
        add("review_spds", mine.get("spd", 0), "Subprojects awaiting your review",
            {"page": "subprojects", "filter": "IN_REVIEW"})
        add("review_lists", mine.get("list", 0), "Participant lists awaiting your review",
            {"page": "subprojects", "filter": "LIST_REVIEW"})
        add("review_musters", mine.get("muster", 0), "Muster rolls awaiting your review",
            {"page": "musterRolls", "filter": "IN_REVIEW"})
        add("review_changes", mine.get("change", 0), "Participant exits and replacements awaiting your review",
            {"page": "subprojects", "filter": "CHANGE_REVIEW"})
        add("review_completions", mine.get("completion", 0), "Completion reports awaiting your review",
            {"page": "subprojects", "filter": "COMPLETION_SUBMITTED"})
        add("review_cmcs", mine.get("cmc", 0), "Committees (CMC) awaiting your review",
            {"page": "committees", "filter": "IN_REVIEW"})
        add("review_payrolls", mine.get("payroll", 0), "Payrolls awaiting your PAA review",
            {"page": "payrolls", "filter": "PAA_REVIEW"})
        add("review_epayments", mine.get("epayment", 0), "Electronic payment lists awaiting your review or approval",
            {"page": "payrolls", "filter": "EPAYMENT_REVIEW"})
        from .workflow_models import PwpPayrollBatch
        batches = PwpPayrollBatch.objects.filter(programme__in=scoped(PwpProgramme.objects.filter(is_active=True), user))
        add("returned_payrolls", batches.filter(status=PwpPayrollBatch.RETURNED).count(),
            "Payrolls a PAA returned", {"page": "payrolls", "filter": "RETURNED"}, rights["payroll"])
        add("epayment_lists", batches.filter(status=PwpPayrollBatch.EPAYMENT).count(),
            "Payrolls approved by every PAA: prepare the electronic payment lists",
            {"page": "payrolls", "filter": "EPAYMENT"}, rights["payroll"])
        add("review_payment_cases", mine.get("case", 0), "Unpaid and underpaid payments awaiting your review",
            {"page": "reconciliation", "filter": "IN_REVIEW"})
        from .workflow_models import PwpPaymentCase
        add("returned_payment_cases", PwpPaymentCase.objects.filter(batch__in=batches, created_by=user,
                                                                    status=PwpPaymentCase.RETURNED).count(),
            "Your unpaid and underpaid payments returned for correction",
            {"page": "reconciliation", "filter": "RETURNED"})
        add("record_payments", batches.filter(status=PwpPayrollBatch.ACCEPTANCE,
                                              payroll__status="APPROVE_FOR_PAYMENT").count(),
            "Payrolls being paid: record payments made outside the electronic lists",
            {"page": "payrolls", "filter": "PAYMENT"}, rights["record"])
        add("returned_spds", by_spd.get("RETURNED", 0), "Subprojects returned for correction",
            {"page": "subprojects", "filter": "RETURNED"}, rights["capture"])
        add("register", to_register, "Approved subprojects waiting for participants",
            {"page": "subprojects", "filter": "PARTICIPANTS"}, rights["capture"])
        cmcs = PwpCmc.objects.filter(spd__in=spds)
        add("no_cmc", approved.exclude(pk__in=PwpCmc.objects.values("spd_id")).count(),
            "Approved subprojects without a committee (CMC)", {"page": "committees", "filter": "NONE"},
            rights["capture"])
        add("returned_cmcs", cmcs.filter(status=PwpCmc.RETURNED).count(), "Committees (CMC) returned for correction",
            {"page": "committees", "filter": "RETURNED"}, rights["capture"])
        add("returned_musters", by_muster.get("RETURNED", 0), "Muster rolls returned for correction",
            {"page": "musterRolls", "filter": "RETURNED"}, rights["capture"])
        add("recording", by_muster.get("DRAFT", 0), "Muster rolls still recording attendance",
            {"page": "musterRolls", "filter": "DRAFT"}, rights["capture"])
        add("payroll", awaiting_payroll, "Approved muster rolls waiting for their month's payroll",
            {"page": "payrolls"}, rights["payroll"])
        add("baseline", approved.filter(implementation_status="IN_PROGRESS").exclude(
            photos__kind="BASELINE", photos__is_deleted=False).count(), "Subprojects at work without a baseline photo",
            {"page": "subprojects", "filter": "IN_PROGRESS"}, rights["progress"])
        if rights["progress"]:
            from . import progress
            add("photos_overdue", len(progress.photos_overdue(approved)), "Subprojects with a progress photo overdue",
                {"page": "subprojects", "filter": "PHOTO_OVERDUE"})
            add("updates_due", len(progress.updates_due(approved)),
                "Subprojects to bring up to date after a payment", {"page": "subprojects", "filter": "UPDATE_DUE"})
        add("returned_completions", approved.filter(completion_report__status="RETURNED").count(),
            "Completion reports returned for correction", {"page": "subprojects", "filter": "IN_PROGRESS"},
            rights["completion"])
        add("certificates", approved.filter(implementation_status="COMPLETED").exclude(
            certificates__is_cancelled=False).count(), "Completed subprojects waiting for their certificate",
            {"page": "subprojects", "filter": "COMPLETED"}, rights["certificate"])
        if rights["settings"]:
            programmes = scoped(PwpProgramme.objects.filter(is_active=True), user)
            missing = programmes.exclude(pk__in=PwpWageSettings.objects.values("programme_id")).count() + \
                programmes.filter(pk__in=PwpWageSettings.objects.values("programme_id")).exclude(
                    pk__in=PwpWorkingDaySettings.objects.values("programme_id")).count()
            add("settings", missing, "Programmes missing a wage rate or working-day limits", {"page": "settings"})
        add("sectors", PwpSectorChange.objects.filter(status=PwpSectorChange.PENDING).exclude(created_by=user).count(),
            "Sector changes awaiting your review", {"page": "sectors", "filter": "pending"}, rights["sectors"])
        add("locations", PwpLocationChange.objects.filter(status=PwpLocationChange.PENDING).exclude(created_by=user).count(),
            "Programme location changes awaiting review", {"page": "programmeLocations"}, rights["locations"])

        day = today()
        month = PwpDailyAttendance.objects.filter(muster__in=musters, present=True, work_date__year=day.year,
                                                  work_date__month=day.month)
        participants = lists.filter(status=PwpParticipantList.APPROVED).aggregate(n=Count("participants"))["n"]
        return {
            "rights": rights, "todo": todo,
            "subprojects": {
                "total": sum(by_spd.values()), "review": by_spd.get("IN_REVIEW", 0),
                "returned": by_spd.get("RETURNED", 0),
                "participants": to_register,
                "list_review": by_list.get("IN_REVIEW", 0),
                "attendance": by_list.get("APPROVED", 0),
                "in_progress": approved.filter(implementation_status="IN_PROGRESS").count(),
                "completed": approved.filter(implementation_status="COMPLETED").count(),
                "not_completed": approved.filter(implementation_status="NOT_COMPLETED").count(),
            },
            "muster_rolls": {
                "total": sum(by_muster.values()), "recording": by_muster.get("DRAFT", 0),
                "returned": by_muster.get("RETURNED", 0),
                "review": by_muster.get("IN_REVIEW", 0),
                "awaiting_payroll": awaiting_payroll, "in_payroll": musters.filter(payroll__isnull=False).count(),
            },
            "this_month": {"year": day.year, "month": day.month, "participants": participants or 0,
                           "present_days": month.count(),
                           "workers": month.values("worker_id").distinct().count()},
        }
