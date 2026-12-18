"""Household-first PWP workflow, separate from the legacy individual project API."""
import uuid
from django.conf import settings
from django.db import models


class PwpRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        abstract = True


class PwpProgramme(PwpRecord):
    benefit_plan = models.OneToOneField("social_protection.BenefitPlan", on_delete=models.PROTECT, related_name="pwp_programme")
    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=255)
    location = models.ForeignKey("location.Location", on_delete=models.PROTECT, null=True)
    registration_districts = models.ManyToManyField("location.Location", blank=True, related_name="+")
    # Where the programme operates, as last approved through maker-checker (PwpLocationChange). Households are
    # registered only within these locations (and, for each facilitator, within their own assigned location).
    operating_locations = models.ManyToManyField("location.Location", blank=True, related_name="+")
    pmt_cutoff = models.DecimalField(max_digits=8, decimal_places=4, null=True)
    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=True)


class PwpWageSettings(PwpRecord):
    programme = models.OneToOneField(PwpProgramme, on_delete=models.PROTECT, related_name="wage_settings")
    daily_wage = models.DecimalField(max_digits=18, decimal_places=2)


class PwpWageRate(PwpRecord):
    """A programme's daily wage from a month on. A muster roll takes the rate in force for its own month (the latest
    one starting on or before it), never today's; PwpWageSettings mirrors the rate in force now."""
    programme = models.ForeignKey(PwpProgramme, on_delete=models.PROTECT, related_name="wage_rates")
    effective_from = models.DateField()  # always the first day of a month
    daily_wage = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["programme", "effective_from"], name="pwp_one_wage_rate_per_month")]


class PwpProgrammeMonth(PwpRecord):
    """Month 1, 2, 3... of a programme (its cohort calendar). Once a programme has months, its muster rolls are for
    one of its active months. A month in use can be deactivated, not deleted."""
    programme = models.ForeignKey(PwpProgramme, on_delete=models.PROTECT, related_name="programme_months")
    number = models.PositiveSmallIntegerField()
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["programme", "number"], name="pwp_unique_programme_month_number"),
            models.UniqueConstraint(fields=["programme", "year", "month"], name="pwp_unique_programme_calendar_month"),
        ]


class PwpWorkingDaySettings(PwpRecord):
    programme = models.OneToOneField(PwpProgramme, on_delete=models.PROTECT, related_name="working_day_settings")
    maximum_monthly_days = models.PositiveSmallIntegerField()
    maximum_total_days = models.PositiveSmallIntegerField()


class PwpHousehold(PwpRecord):
    beneficiary = models.OneToOneField("social_protection.GroupBeneficiary", on_delete=models.PROTECT, related_name="pwp_enrollment")
    programme = models.ForeignKey(PwpProgramme, on_delete=models.PROTECT, related_name="households")
    PCT_TARGETED, SELF_TARGETED = "PCT_TARGETED", "SELF_TARGETED"
    TARGETING = ((PCT_TARGETED, "Targeted, not enrolled in PCT"), (SELF_TARGETED, "Self-targeted"))

    household = models.ForeignKey("individual.Group", on_delete=models.PROTECT)
    # how it came in (SRS FR 3.1.1 / 3.1.2): from the targeted households above the PMT cut-off, or self-targeted in
    # a village with few enrolled households, where the PMT score is not a condition (and may be missing)
    targeting = models.CharField(max_length=16, choices=TARGETING, default=PCT_TARGETED)
    pmt_score = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    cutoff_used = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["programme", "household"], name="pwp_unique_programme_household")]


class PwpSector(PwpRecord):
    """A sector subprojects belong to (roads, water, forestry...), kept by PWP settings administrators.

    Retired sectors are deactivated, never deleted, so subprojects keep theirs; only active ones can be chosen.
    """
    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    # the sector's subproject data sheet (SRS FR 3.1.6): [{"key", "label", "type": text|number|date, "required",
    # "unit", "output": true when progress is reported against it}]
    data_sheet_fields = models.JSONField(default=list, blank=True)
    # extra data: "assets", the assets a subproject of this sector may plan or create (classroom, culvert...), which
    # its data sheet's Assets step offers
    json_ext = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return self.name


class PwpSpd(PwpRecord):
    programme = models.ForeignKey(PwpProgramme, on_delete=models.PROTECT, related_name="spds")
    name = models.CharField(max_length=255)
    location = models.ForeignKey("location.Location", on_delete=models.PROTECT)
    sector = models.ForeignKey(PwpSector, on_delete=models.PROTECT, related_name="spds")
    description = models.TextField(blank=True)
    start_date = models.DateField()
    end_date = models.DateField()
    budget = models.DecimalField(max_digits=18, decimal_places=2)
    capture_source = models.CharField(max_length=10, choices=[("WEB", "Web"), ("MOBILE", "Mobile")])
    client_reference = models.UUIDField(unique=True, default=uuid.uuid4)
    details = models.JSONField(default=dict, blank=True)
    # extra data, kept by spd_sheet.py and spd_attachments.py: the subproject data sheet (SPDS) "financial_year"
    # ("2026/27") and "sheet" sections, and its supporting documents ("attachments")
    json_ext = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=24, default="IN_REVIEW")
    # the open (or last) request on the approval engine; the flow decides who signs (see approvals.py)
    approval_request = models.UUIDField(null=True, blank=True)
    paa_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    tmu_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # where the work is (SRS FR 3.1.22-3.1.27), apart from the approval `status`: NOT_STARTED until its first muster
    # roll, IN_PROGRESS, COMPLETION_SUBMITTED while its completion report is reviewed, then COMPLETED or NOT_COMPLETED
    implementation_status = models.CharField(max_length=24, default="NOT_STARTED")
    completed_on = models.DateField(null=True, blank=True)


class PwpMuster(PwpRecord):
    spd = models.ForeignKey(PwpSpd, on_delete=models.PROTECT, related_name="musters")
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    maximum_days = models.PositiveSmallIntegerField()
    maximum_monthly_days = models.PositiveSmallIntegerField()
    maximum_total_days = models.PositiveSmallIntegerField()
    daily_wage = models.DecimalField(max_digits=18, decimal_places=2)
    status = models.CharField(max_length=24, default="DRAFT")
    approval_request = models.UUIDField(null=True, blank=True)
    programme_month = models.ForeignKey(PwpProgrammeMonth, null=True, blank=True, on_delete=models.PROTECT,
                                        related_name="musters")
    paa_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    tmu_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # the payroll of its programme and month, over every location (several muster rolls share it)
    payroll = models.ForeignKey("payroll.Payroll", null=True, blank=True, on_delete=models.PROTECT, related_name="pwp_musters")
    # CMC member and LSP daily rates in force for the muster's month (empty when the programme has none)
    cmc_daily_wage = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    lsp_daily_wage = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["spd", "year", "month"], name="pwp_unique_spd_month")]


class PwpParticipantList(PwpRecord):
    """Who works on an SPD: members of the programme's registered households at the SPD's location.

    Drafted by a facilitator, then approved by PAA and TMU (like the SPD and its musters); only an approved list
    lets muster rolls be created, and only its members can be marked present.
    """
    DRAFT, IN_REVIEW, APPROVED, RETURNED = "DRAFT", "IN_REVIEW", "APPROVED", "RETURNED"
    EDITABLE = (DRAFT, RETURNED)

    spd = models.OneToOneField(PwpSpd, on_delete=models.PROTECT, related_name="participant_list")
    status = models.CharField(max_length=24, default=DRAFT)
    approval_request = models.UUIDField(null=True, blank=True)
    paa_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    tmu_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")


class PwpParticipant(PwpRecord):
    """A household member registered to work on an SPD; the household is inherited from the programme."""
    participant_list = models.ForeignKey(PwpParticipantList, on_delete=models.CASCADE, related_name="participants")
    enrollment = models.ForeignKey(PwpHousehold, on_delete=models.PROTECT, related_name="spd_participants")
    individual = models.ForeignKey("individual.Individual", on_delete=models.PROTECT, related_name="+")
    # set by an approved participant change: a replacement works from `joined_on`, a leaving member until the day
    # before `exited_on`
    joined_on = models.DateField(null=True, blank=True)
    exited_on = models.DateField(null=True, blank=True)
    exit_reason = models.CharField(max_length=16, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["participant_list", "individual"], name="pwp_unique_spd_participant")]

    def active_on(self, day):
        return (self.joined_on is None or day >= self.joined_on) and (self.exited_on is None or day < self.exited_on)


class PwpParticipantChange(PwpRecord):
    """A participant leaving an approved list (drop-out, death, migration...), optionally replaced: raised by a
    facilitator, approved by PAA then TMU, and only then applied. The list itself stays locked."""
    REASONS = ("DROPOUT", "DEATH", "MIGRATION", "INELIGIBLE", "OTHER")
    IN_REVIEW, APPROVED, RETURNED, WITHDRAWN = "IN_REVIEW", "APPROVED", "RETURNED", "WITHDRAWN"

    participant_list = models.ForeignKey(PwpParticipantList, on_delete=models.CASCADE, related_name="changes")
    participant = models.ForeignKey(PwpParticipant, on_delete=models.CASCADE, related_name="changes")
    reason = models.CharField(max_length=16)
    effective_date = models.DateField()
    replacement_enrollment = models.ForeignKey(PwpHousehold, null=True, blank=True, on_delete=models.PROTECT,
                                               related_name="+")
    replacement = models.ForeignKey("individual.Individual", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    note = models.TextField(blank=True)
    status = models.CharField(max_length=16, default=IN_REVIEW)
    approval_request = models.UUIDField(null=True, blank=True)
    paa_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    tmu_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["participant"], condition=models.Q(status="IN_REVIEW"),
                                               name="pwp_one_open_participant_change")]


class PwpMusterDay(PwpRecord):
    """One working day of a muster roll (Day 1 to N), recorded in order: a day opens once the one before it is
    completed, and completing a day needs every listed household marked present or absent."""
    CAPTURED, COMPLETED = "CAPTURED", "COMPLETED"

    muster = models.ForeignKey(PwpMuster, on_delete=models.CASCADE, related_name="days")
    day_number = models.PositiveSmallIntegerField()
    work_date = models.DateField()
    status = models.CharField(max_length=16, default=CAPTURED)
    # the LSP who recorded the day (themselves, or a clerk on their behalf)
    lsp = models.ForeignKey("PwpLsp", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["muster", "day_number"], name="pwp_unique_muster_day_number"),
            models.UniqueConstraint(fields=["muster", "work_date"], name="pwp_unique_muster_day_date"),
        ]


class PwpDailyAttendance(PwpRecord):
    muster = models.ForeignKey(PwpMuster, on_delete=models.PROTECT, related_name="attendance")
    enrollment = models.ForeignKey(PwpHousehold, on_delete=models.PROTECT)
    worker = models.ForeignKey("individual.Individual", null=True, blank=True, on_delete=models.PROTECT)
    work_date = models.DateField()
    present = models.BooleanField(default=False)
    remarks = models.CharField(max_length=1000, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["muster", "enrollment", "work_date"], name="pwp_unique_household_work_day")]


class PwpWorkflowEvent(PwpRecord):
    object_id = models.UUIDField(db_index=True)
    action = models.CharField(max_length=40)
    from_status = models.CharField(max_length=24, blank=True)
    to_status = models.CharField(max_length=24, blank=True)
    comment = models.TextField(blank=True)


class PwpLocationChange(PwpRecord):
    """A proposed set of operating locations for a programme (maker), approved or returned by another user (checker).

    Only an approved change takes effect; until then the programme keeps operating where it was last approved.
    """
    PENDING, APPROVED, RETURNED, WITHDRAWN = "PENDING", "APPROVED", "RETURNED", "WITHDRAWN"
    STATUSES = [(PENDING, "Pending review"), (APPROVED, "Approved"), (RETURNED, "Returned"), (WITHDRAWN, "Withdrawn")]

    programme = models.ForeignKey(PwpProgramme, on_delete=models.PROTECT, related_name="location_changes")
    # the full proposed configuration, not only the difference
    locations = models.ManyToManyField("location.Location", blank=True, related_name="+")
    # the approved configuration when the change was submitted, so reviewers see what is added and removed
    previous_location_ids = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=STATUSES, default=PENDING)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["programme"], condition=models.Q(status="PENDING"),
                                               name="pwp_one_pending_location_change")]


class PwpSectorChange(PwpRecord):
    """A proposed new sector or a proposed edit of one (maker), approved or returned by another user (checker).

    The sector list changes only when a proposal is approved.
    """
    PENDING, APPROVED, RETURNED, WITHDRAWN = "PENDING", "APPROVED", "RETURNED", "WITHDRAWN"
    STATUSES = [(PENDING, "Pending review"), (APPROVED, "Approved"), (RETURNED, "Returned"), (WITHDRAWN, "Withdrawn")]

    # empty for a proposed new sector; set on approval
    sector = models.ForeignKey(PwpSector, null=True, blank=True, on_delete=models.PROTECT, related_name="changes")
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    data_sheet_fields = models.JSONField(default=list, blank=True)
    json_ext = models.JSONField(default=dict, blank=True)
    # what the sector was when the change was proposed, so reviewers see what changes
    previous = models.JSONField(null=True, blank=True)
    note = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=STATUSES, default=PENDING)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["sector"], condition=models.Q(status="PENDING"),
                                               name="pwp_one_pending_sector_change")]


class PwpPayrollBatch(PwpRecord):
    """The one payroll of a programme for a month: every approved muster roll of the programme's subprojects, in every
    location, paid per household. A month is never paid twice. `region` is left empty: it was set only on the
    per-region payrolls generated before payrolls covered the whole month."""
    programme = models.ForeignKey(PwpProgramme, on_delete=models.PROTECT, related_name="payroll_batches")
    region = models.ForeignKey("location.Location", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    payroll = models.OneToOneField("payroll.Payroll", on_delete=models.PROTECT, related_name="pwp_batch")
    households = models.PositiveIntegerField(default=0)
    present_days = models.PositiveIntegerField(default=0)
    amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    # {payee type: {"payees", "days", "amount"}} for BENEFICIARY, CMC and LSP lines
    breakdown = models.JSONField(default=dict, blank=True)
    # Where the payroll is before payment (SRS FR 3.1.14, 3.1.17, 3.1.18): each PAA reviews its share (PAA_REVIEW),
    # TMU prepares the PAAs' electronic payment lists (EPAYMENT), each PAA reviews and approves its list
    # (EPAYMENT_REVIEW), then the payroll goes to acceptance (ACCEPTANCE) and on to the payment window. RETURNED: a
    # PAA sent its share or list back. Payrolls generated before these reviews existed are in ACCEPTANCE.
    PAA_REVIEW, RETURNED, EPAYMENT, EPAYMENT_REVIEW, ACCEPTANCE = (
        "PAA_REVIEW", "RETURNED", "EPAYMENT", "EPAYMENT_REVIEW", "ACCEPTANCE")
    status = models.CharField(max_length=20, default=PAA_REVIEW)
    # when every line was first paid (SRS FR 3.1.23): its subprojects' data sheets are then brought up to date
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["programme", "year", "month"], name="pwp_one_payroll_per_month")]


class PwpPayrollReview(PwpRecord):
    """One PAA's review of its share of a month's payroll (SRS FR 3.1.14): the lines of the subprojects in that PAA,
    reviewed on the PWP_PAYROLL_APPROVAL flow before the payroll can go on."""
    IN_REVIEW, APPROVED, RETURNED = "IN_REVIEW", "APPROVED", "RETURNED"
    batch = models.ForeignKey(PwpPayrollBatch, on_delete=models.CASCADE, related_name="reviews")
    paa = models.ForeignKey("location.Location", on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=24, default=IN_REVIEW)
    approval_request = models.UUIDField(null=True, blank=True)
    payees = models.PositiveIntegerField(default=0)
    amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["batch", "paa"], name="pwp_one_payroll_review_per_paa")]


class PwpEpaymentList(PwpRecord):
    """One PAA's electronic payment list for a month's payroll (SRS FR 3.1.17, 3.1.18): its lines paired with the
    verified, pre-audited payment accounts the payment module holds, prepared by TMU and reviewed and approved by the
    PAA on the PWP_EPAYMENT_APPROVAL flow. `lines` is the list as prepared: [{benefit_id, payee, payee_type,
    amount, account_id, account, fsp_type, fsp_name}], account fields empty for a line with no eligible account (it is
    paid outside the electronic lists and recorded by hand)."""
    IN_REVIEW, APPROVED, RETURNED = "IN_REVIEW", "APPROVED", "RETURNED"
    batch = models.ForeignKey(PwpPayrollBatch, on_delete=models.CASCADE, related_name="epayment_lists")
    paa = models.ForeignKey("location.Location", on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=24, default=IN_REVIEW)
    approval_request = models.UUIDField(null=True, blank=True)
    lines = models.JSONField(default=list, blank=True)
    with_account = models.PositiveIntegerField(default=0)
    with_account_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    without_account = models.PositiveIntegerField(default=0)
    without_account_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["batch", "paa"], name="pwp_one_epayment_list_per_paa")]


class PwpPaymentReceipt(PwpRecord):
    """A payment receipt note (SRS FR 3.1.19), numbered in sequence: one for each payment of a payroll line. ELECTRONIC
    receipts follow the transfers the payment module records as paid (settled), one per transfer; MANUAL ones are
    payments made outside the electronic lists (committee members, service providers, households without an account),
    recorded by TMU. A line paid in parts (underpaid, then its balance) has a receipt for each part. `covers` is how
    much of the line's amount due the payment settles: the line's amount for a transfer (the provider's charge is not
    a shortfall), the amount paid for a payment by hand."""
    ELECTRONIC, MANUAL = "ELECTRONIC", "MANUAL"
    number = models.CharField(max_length=32, unique=True)
    batch = models.ForeignKey(PwpPayrollBatch, on_delete=models.PROTECT, related_name="receipts")
    benefit = models.ForeignKey("payroll.BenefitConsumption", on_delete=models.PROTECT, related_name="pwp_receipts")
    paa = models.ForeignKey("location.Location", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    method = models.CharField(max_length=12, default=ELECTRONIC)
    payee = models.CharField(max_length=255)
    payee_type = models.CharField(max_length=16)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    paid_at = models.DateTimeField()
    reference = models.CharField(max_length=100, blank=True, default="")
    account = models.CharField(max_length=64, blank=True, default="")  # masked
    channel = models.CharField(max_length=100, blank=True, default="")  # FSP, or cash / cheque for a manual payment
    paylist_item = models.UUIDField(null=True, blank=True, unique=True)  # one receipt per settled transfer
    covers = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    details = models.JSONField(default=dict, blank=True)  # household, days, period, places, programme


class PwpPaymentCase(PwpRecord):
    """An unpaid or underpaid payroll line (SRS FR 3.1.20), recorded with its reason and reviewed on the
    PWP_PAYMENT_CASE_APPROVAL flow before it counts in the reconciliation.

    UNPAID: the payee was not paid (nothing paid on the line, and it is on no electronic list awaiting payment).
    UNDERPAID: the payee got `amount_paid`, less than due. Either the line had not been paid (`paid_before` false:
    a part payment by hand, with its reference and date, which gets its receipt once approved) or it had been
    recorded paid, electronically or by hand (`paid_before` true: the payee says or the provider reports they got
    less; the shortfall is deducted from what the receipts cover).
    Once approved, the case stands until the line's balance is paid by hand (`record_manual_payments`), which resolves
    it. The maker may cancel it while it is under review or returned, and correct and resubmit it when returned."""
    UNPAID, UNDERPAID = "UNPAID", "UNDERPAID"
    IN_REVIEW, APPROVED, RETURNED, CANCELLED, RESOLVED = "IN_REVIEW", "APPROVED", "RETURNED", "CANCELLED", "RESOLVED"
    OPEN = (IN_REVIEW, RETURNED, APPROVED)  # at most one per line
    batch = models.ForeignKey(PwpPayrollBatch, on_delete=models.PROTECT, related_name="payment_cases")
    benefit = models.ForeignKey("payroll.BenefitConsumption", on_delete=models.PROTECT, related_name="pwp_payment_cases")
    paa = models.ForeignKey("location.Location", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    kind = models.CharField(max_length=12)
    status = models.CharField(max_length=24, default=IN_REVIEW)
    approval_request = models.UUIDField(null=True, blank=True)
    amount_due = models.DecimalField(max_digits=18, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    shortfall = models.DecimalField(max_digits=18, decimal_places=2)
    paid_before = models.BooleanField(default=False)
    reason = models.CharField(max_length=32)
    note = models.TextField(blank=True, default="")
    reference = models.CharField(max_length=100, blank=True, default="")
    paid_on = models.DateField(null=True, blank=True)
    channel = models.CharField(max_length=100, blank=True, default="")
    receipt = models.ForeignKey(PwpPaymentReceipt, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["benefit"], condition=models.Q(status__in=("IN_REVIEW", "RETURNED", "APPROVED")),
                                               name="pwp_one_open_payment_case_per_line")]


# --- Community Management Committees and Local Service Providers (SRS FR 3.1.5, 3.1.9-3.1.13) ---

class PwpCmc(PwpRecord):
    """The Community Management Committee of one subproject. Drafted by a data entry clerk and approved through the
    CMC review flow; only an approved committee's members are recorded on muster rolls and paid."""
    DRAFT, IN_REVIEW, APPROVED, RETURNED = "DRAFT", "IN_REVIEW", "APPROVED", "RETURNED"
    EDITABLE = (DRAFT, RETURNED)

    spd = models.OneToOneField(PwpSpd, on_delete=models.PROTECT, related_name="cmc")
    name = models.CharField(max_length=255)
    formed_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=24, default=DRAFT)
    approval_request = models.UUIDField(null=True, blank=True)


class PwpCmcMember(PwpRecord):
    """A person sitting on a CMC. Chair, secretary and treasurer are held by one active member each."""
    CHAIR, SECRETARY, TREASURER, MEMBER = "CHAIR", "SECRETARY", "TREASURER", "MEMBER"
    POSITIONS = (CHAIR, SECRETARY, TREASURER, MEMBER)
    SINGLE = (CHAIR, SECRETARY, TREASURER)

    cmc = models.ForeignKey(PwpCmc, on_delete=models.CASCADE, related_name="members")
    individual = models.ForeignKey("individual.Individual", on_delete=models.PROTECT, related_name="+")
    position = models.CharField(max_length=16, default=MEMBER)
    phone = models.CharField(max_length=32, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["cmc", "individual"], name="pwp_unique_cmc_member"),
            models.UniqueConstraint(fields=["cmc", "position"], condition=models.Q(
                is_active=True, position__in=("CHAIR", "SECRETARY", "TREASURER")), name="pwp_one_cmc_officer_per_position"),
        ]


class PwpLsp(PwpRecord):
    """A Local Service Provider registered for a PAA. Linked to a user account, the LSP records attendance on the
    subprojects they are assigned to."""
    individual = models.ForeignKey("individual.Individual", on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey("location.Location", on_delete=models.PROTECT, related_name="+")
    nin = models.CharField(max_length=32, blank=True)
    phone = models.CharField(max_length=32)
    skill = models.CharField(max_length=255, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["individual"], condition=models.Q(is_active=True), name="pwp_one_active_lsp_per_person"),
            models.UniqueConstraint(fields=["nin"], condition=models.Q(is_active=True) & ~models.Q(nin=""), name="pwp_unique_active_lsp_nin"),
            models.UniqueConstraint(fields=["phone"], condition=models.Q(is_active=True), name="pwp_unique_active_lsp_phone"),
            models.UniqueConstraint(fields=["user"], condition=models.Q(is_active=True, user__isnull=False), name="pwp_one_active_lsp_per_user"),
        ]


class PwpLspAssignment(PwpRecord):
    """An LSP serving a subproject from `start_date` until `end_date` (open-ended when empty)."""
    lsp = models.ForeignKey(PwpLsp, on_delete=models.PROTECT, related_name="assignments")
    spd = models.ForeignKey(PwpSpd, on_delete=models.PROTECT, related_name="lsp_assignments")
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["lsp", "spd"], name="pwp_unique_lsp_assignment")]

    def active_on(self, day):
        return self.start_date <= day and (self.end_date is None or day <= self.end_date)


class PwpStaffRate(PwpRecord):
    """A programme's daily rate for CMC members or LSPs from a month on; a muster roll keeps the rate of its month."""
    CMC, LSP = "CMC", "LSP"
    KINDS = (CMC, LSP)

    programme = models.ForeignKey(PwpProgramme, on_delete=models.PROTECT, related_name="staff_rates")
    kind = models.CharField(max_length=8)
    effective_from = models.DateField()
    daily_rate = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["programme", "kind", "effective_from"], name="pwp_one_staff_rate_per_month")]


class PwpStaffAttendance(PwpRecord):
    """A CMC member's or LSP's attendance on one working day of a muster roll."""
    CMC, LSP = "CMC", "LSP"

    muster = models.ForeignKey(PwpMuster, on_delete=models.PROTECT, related_name="staff_attendance")
    kind = models.CharField(max_length=8)
    cmc_member = models.ForeignKey(PwpCmcMember, null=True, blank=True, on_delete=models.PROTECT, related_name="attendance")
    lsp = models.ForeignKey(PwpLsp, null=True, blank=True, on_delete=models.PROTECT, related_name="attendance")
    individual = models.ForeignKey("individual.Individual", on_delete=models.PROTECT, related_name="+")
    work_date = models.DateField()
    present = models.BooleanField(default=False)
    remarks = models.CharField(max_length=1000, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["muster", "individual", "work_date"], name="pwp_unique_staff_work_day")]



# --- Subproject progress and completion (SRS FR 3.1.6, 3.1.22-3.1.27) ---

class PwpSpdPhoto(PwpRecord):
    """A photograph of a subproject site: the baseline before work starts, a progress photo at a checkpoint (day 10,
    20 ... of the work period), or a completion photo. Files are kept in the default storage; removing a photo hides
    it and keeps the record."""
    BASELINE, PROGRESS, COMPLETION = "BASELINE", "PROGRESS", "COMPLETION"
    KINDS = (BASELINE, PROGRESS, COMPLETION)

    spd = models.ForeignKey(PwpSpd, on_delete=models.PROTECT, related_name="photos")
    kind = models.CharField(max_length=16)
    checkpoint_day = models.PositiveSmallIntegerField(null=True, blank=True)
    taken_on = models.DateField()
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    caption = models.CharField(max_length=500, blank=True)
    file_path = models.CharField(max_length=500)
    mime_type = models.CharField(max_length=50)
    size = models.PositiveIntegerField(default=0)
    is_deleted = models.BooleanField(default=False)


class PwpProgressUpdate(PwpRecord):
    """The subproject data sheet brought up to date after a payment (FR 3.1.23): progress on each planned output,
    with person-days and amounts paid to date taken from the muster rolls and payrolls. Never changes the approved
    data sheet itself."""
    DRAFT, SUBMITTED = "DRAFT", "SUBMITTED"

    spd = models.ForeignKey(PwpSpd, on_delete=models.PROTECT, related_name="progress_updates")
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    # [{"key", "label", "unit", "planned", "actual"}]
    outputs = models.JSONField(default=list, blank=True)
    progress_percent = models.DecimalField(max_digits=5, decimal_places=2)
    person_days_to_date = models.PositiveIntegerField(default=0)
    # what the subproject's approved muster rolls earned, and what of it was actually paid (payment reconciliation)
    amount_due_to_date = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    amount_paid_to_date = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    # the paid payroll of the month this update follows (FR 3.1.23), when there is one
    payroll_batch = models.ForeignKey("PwpPayrollBatch", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="progress_updates")
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=16, default=DRAFT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["spd", "year", "month"], name="pwp_one_progress_update_per_month")]


class PwpCompletionReport(PwpRecord):
    """The PAA's report that a subproject's work has ended (FR 3.1.25), reviewed on the PWP_COMPLETION_APPROVAL flow.
    Approved, it sets the subproject COMPLETED (or NOT_COMPLETED, with the reason)."""
    DRAFT, IN_REVIEW, APPROVED, RETURNED = "DRAFT", "IN_REVIEW", "APPROVED", "RETURNED"
    EDITABLE = (DRAFT, RETURNED)
    COMPLETED, NOT_COMPLETED = "COMPLETED", "NOT_COMPLETED"

    spd = models.OneToOneField(PwpSpd, on_delete=models.PROTECT, related_name="completion_report")
    outcome = models.CharField(max_length=16, default=COMPLETED)
    completion_date = models.DateField()
    outputs = models.JSONField(default=list, blank=True)
    total_person_days = models.PositiveIntegerField(default=0)
    total_paid = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    cmc_signoff_by = models.CharField(max_length=255, blank=True)
    cmc_signoff_on = models.DateField(null=True, blank=True)
    not_completed_reason = models.TextField(blank=True)
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=24, default=DRAFT)
    approval_request = models.UUIDField(null=True, blank=True)


class PwpCertificate(PwpRecord):
    """A completion certificate issued by TMU for a completed subproject (FR 3.1.26, RPT-11). One active
    certificate per subproject; a cancelled one keeps its number and a new one gets the next."""
    spd = models.ForeignKey(PwpSpd, on_delete=models.PROTECT, related_name="certificates")
    number = models.CharField(max_length=64, unique=True)
    issued_on = models.DateField()
    paa = models.ForeignKey("location.Location", on_delete=models.PROTECT, related_name="+")
    year = models.PositiveSmallIntegerField()
    sequence = models.PositiveIntegerField()
    prints = models.PositiveIntegerField(default=0)
    is_cancelled = models.BooleanField(default=False)
    cancelled_reason = models.TextField(blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["spd"], condition=models.Q(is_cancelled=False), name="pwp_one_active_certificate"),
            models.UniqueConstraint(fields=["paa", "year", "sequence"], name="pwp_certificate_sequence"),
        ]
