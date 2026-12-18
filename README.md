# openIMIS Backend Public Works Programs module

The module now also implements a household-first PWP workflow: defined programmes,
above-cutoff PMT registration, web/mobile SPD capture, PAA → TMU approvals, monthly
household attendance and native TASAFMIS payroll generation. The implementation
is in `workflow_models.py`, `workflow.py`, and `workflow_schema.py`; deployment and
role setup are documented in the TASAFMIS workspace's `docs/PWP_MODULE.md`.

The following section describes the retained legacy individual attendance API.

Cash-for-work support for openIMIS social protection. The module builds on
`social_protection` rather than duplicating it:

| Concept            | Owned by                          |
|--------------------|-----------------------------------|
| Programme          | `social_protection.BenefitPlan`   |
| Work type          | `social_protection.Activity`      |
| Project / worksite | `social_protection.Project`       |
| Worker enrolment   | `social_protection.Beneficiary.project` |
| **Daily attendance** | **`public_works_programs.WorkAttendance`** |

## Models

### `WorkAttendance` (`HistoryModel`)

| Field          | Type                                | Notes |
|----------------|-------------------------------------|-------|
| `project`      | FK `social_protection.Project`      | fixed after creation |
| `beneficiary`  | FK `social_protection.Beneficiary`  | fixed after creation |
| `work_date`    | date                                | not in the future |
| `status`       | `PRESENT` / `ABSENT` / `EXCUSED`    | default `PRESENT` |
| `hours_worked` | decimal(5,2), optional              | 0–24 |
| `remarks`      | string(1024), optional              | |

Rules (enforced in `validation.py`, uniqueness also by a partial DB constraint):

* the project must be in one of `work_attendance_allowed_project_statuses` (default `IN_PROGRESS`);
* the beneficiary must be `ACTIVE` and enrolled in that project;
* one active (non-deleted) record per project, beneficiary and day.

Records are location-scoped through the beneficiary's individual (`Beneficiary.get_queryset`).

## GraphQL

* Query: `workAttendance` (filters: `project_Id`, `beneficiary_Id`, `workDate_*`, `status`, `isDeleted`,
  `beneficiary_Individual_FirstName_*`, `beneficiary_Individual_LastName_*`, `clientMutationId`)
* Mutations: `createWorkAttendance`, `updateWorkAttendance`, `deleteWorkAttendance` (soft delete, `ids: [UUID]`)

## Services

`WorkAttendanceService` (`core.services.BaseService`) with service signals
`work_attendance_service.create|update|delete`.

## Configuration (`ModuleConfiguration`, module `public_works_programs`)

| Key | Default |
|-----|---------|
| `gql_work_attendance_search_perms` | `["215001"]` |
| `gql_work_attendance_create_perms` | `["215002"]` |
| `gql_work_attendance_update_perms` | `["215003"]` |
| `gql_work_attendance_delete_perms` | `["215004"]` |
| `work_attendance_allowed_project_statuses` | `["IN_PROGRESS"]` |

Rights are discovered by core's `modulesPermissions` query, so they appear in the
role editor automatically. They are **not** granted to any role by migration (core
`release/25.10` no longer manages role rights through migrations); assign them to
roles in the admin UI. IMIS administrators pass every check.

## Tests

```bash
python manage.py test public_works_programs --keepdb
```

## Community Management Committees and Local Service Providers (CS-PW SRS FR 3.1.5, 3.1.9–3.1.13)

`cmc_lsp.py` (actions) and `cmc_lsp_schema.py` (queries) add the subproject's committee and its local service
providers to the household-first workflow:

| Model | Purpose |
|-------|---------|
| `PwpCmc` / `PwpCmcMember` | One committee per approved subproject; chair, secretary and treasurer held once each. Reviewed on the `PWP_CMC_APPROVAL` flow. |
| `PwpLsp` / `PwpLspAssignment` | LSPs registered per PAA (district), optionally linked to a user account, assigned to subprojects with dates. |
| `PwpStaffRate` | Dated CMC and LSP daily rates per programme; a muster roll keeps the rates of its month (`cmc_daily_wage`, `lsp_daily_wage`). |
| `PwpStaffAttendance` | CMC members' and LSPs' attendance per muster day, sent as `staff_entries` with `save_attendance`. A day completes only when every approved CMC member and assigned LSP is recorded. |

Actions on `executePwp`: `save_cmc`, `submit_cmc`, `reopen_cmc`, `paa_cmc`, `tmu_cmc`, `review_cmc`, `save_lsp`,
`deactivate_lsp`, `assign_lsp`, `end_lsp_assignment`, `save_staff_rate`, `delete_staff_rate`.
Queries: `pwpCmc`, `pwpCmcs`, `pwpLsps`, `pwpLsp`, `pwpStaffRates`, `pwpMyLsp`; `pwpSpd` gains `cmc` and `lsps`,
`pwpMuster` gains `staff`. The regional payroll pays CMC members and LSPs as their own lines (`json_ext.payee_type`
`CMC` / `LSP`, households `BENEFICIARY`) and `PwpPayrollBatch.breakdown` totals each payee type.

| Right | Default | Use |
|-------|---------|-----|
| `gql_pwp_cmc_lsp_manage_perms` | `215018` | Register CMCs and LSPs, assign LSPs |
| `gql_pwp_lsp_capture_perms` | `215014` | An LSP account records attendance on its assigned subprojects only |

## Subproject progress, completion and certificates (CS-PW SRS FR 3.1.6, 3.1.22–3.1.27)

`progress.py` holds the actions; they run through `executePwp` like the rest of the workflow.

- **Sector data sheets.** `PwpSector.data_sheet_fields` lists a sector's data sheet fields: `key`, `label`, `type`
  (text, number or date), `required`, `unit`, and `output` for the planned outputs that progress is reported
  against. The list goes through the sector maker-checker (`propose_sector` with `data_sheet_fields`). A subproject's
  `details` are checked against it on `capture_spd` and `update_spd`.
- **Photos** (`upload_photo`, `remove_photo`, right 215019). A photo is a base64 JPEG, PNG or WebP of at most
  `photo_max_bytes`, with optional GPS. Kinds:
  - BASELINE, taken before work. `submit_muster` refuses a roll without one while `baseline_photo_required` is on.
  - PROGRESS, at checkpoints every `photo_interval_days` over `photo_period_days` from the first worked day.
  - COMPLETION.

  Files go to the default storage under `pwp/spd/<id>/`. They are served at `GET /api/public_works_programs/photos/<id>/`
  to users with a progress, completion, certificate or PWP search right in the subproject's area.
- **Progress updates** (`save_progress`, `submit_progress`, right 215019). There is one per subproject and month. It
  records the outputs achieved against the planned ones and a progress percentage, which cannot fall below an earlier
  month's. Person-days come from approved muster rolls. Two amounts are recorded:
  - `amount_due_to_date`: what those rolls earned on payrolls.
  - `amount_paid_to_date`: what was actually paid, from payment reconciliation. A payroll line is shared between the
    rolls it pays in proportion to what was earned on each.
- **Progress after payment (FR 3.1.23).**
  - When every line of a payroll is first paid, `PwpPayrollBatch.paid_at` is set by `payments.mark_paid`, through
    `payment_stage` or `record_manual_payments`.
  - Each subproject still at work whose approved rolls were in that payroll then owes a submitted progress update for
    the payroll's month (`progress.updates_due`).
  - The update records the payroll it follows (`payroll_batch`).
  - The Progress tab shows what is due, the Hub counts it (`updates_due`), and `pwpSpds(status: "UPDATE_DUE")` lists
    those subprojects.
- **Overdue photos (FR 3.1.22).** A checkpoint past its due date without a photo is OVERDUE on the Progress tab. The
  Hub counts subprojects with one (`photos_overdue`), and `pwpSpds(status: "PHOTO_OVERDUE")` lists them.
- Migration `0035_progress_after_payment` adds `paid_at`, `amount_due_to_date` and `payroll_batch`. Earlier updates
  keep the amount they recorded as `amount_due_to_date`.
- **Completion report** (`save_completion`, `submit_completion`, right 215020; `paa_completion`, `tmu_completion`
  and `review_completion` on the `PWP_COMPLETION_APPROVAL` flow).
  - COMPLETED needs the CMC sign-off, a completion photo and every output achieved.
  - NOT_COMPLETED needs the reason.
  - Every muster roll must be approved first.

  Once approved, `PwpSpd.implementation_status` becomes COMPLETED or NOT_COMPLETED and `completed_on` is set. No more
  muster rolls or photos are taken after that. The status runs NOT_STARTED, then IN_PROGRESS from the first muster
  roll, then COMPLETION_SUBMITTED while the report is in review (derived, not stored), then COMPLETED or NOT_COMPLETED.
- **Certificates** (`issue_certificate`, `print_certificate`, `cancel_certificate`, right 215025).
  - A certificate needs an approved COMPLETED report.
  - Numbers are `CSPW/<PAA code>/<year>/<0001>`, a sequence per PAA and year.
  - One certificate is active per subproject. A cancelled one keeps its number and needs a reason.
  - Each print is counted. `pwpCertificate(certificateId)` returns what the printed certificate shows.
- **Queries.**
  - `pwpSpd` adds `progress` (photos, checkpoints, progress updates, to-date totals, completion report with its
    review, certificate), `implementation_status` and `sector_fields`.
  - `pwpSpds` filters on `implementation` (or `status`), using NOT_STARTED, IN_PROGRESS, COMPLETION_SUBMITTED,
    COMPLETED or NOT_COMPLETED.
  - `pwpHub` counts completion reviews, subprojects at work without a baseline photo, returned completion reports and
    certificates to issue.
- Migration `0025_progress_completion` sets subprojects that already have muster rolls to IN_PROGRESS and seeds the
  completion flow.

## Reports (CS-PW SRS RPT-01 to RPT-11, FR 3.1.3, 3.1.15, 3.1.16)

`reports.py` builds every report. Each one returns columns, rows, totals and an optional summary. You can read it in
two ways:

- `pwpReports` lists the reports and `pwpReport(code, filters)` returns one.
- `GET /api/public_works_programs/reports/<code>/xlsx/?year=&month=&...` gives the same report as an Excel workbook.

Both need `gql_pwp_report_perms`, which defaults to the PWP search right 215001. Filters are `programme_id`,
`location_id` (any level), `sector_id`, `year` and `month`, `outcome` (RPT-10) and `spd_id` (RPT-05). Rows are limited
to the user's area.

| Code | Report | SRS |
|------|--------|-----|
| ENROLLED | Enrolled participants with their targeting, approved CMC members and assigned LSPs. Filter on a village for the village list. | RPT-01, FR 3.1.3 |
| SUBPROJECTS | Subprojects, with a summary by sector | RPT-02 |
| MUSTER_SUMMARY | Muster rolls of a month by PAA and status, plus running subprojects with no roll | RPT-03 |
| MUSTER_DETAIL | Every muster roll of a month | RPT-04 |
| PROGRESS | Latest progress, outputs, photos and checkpoints per subproject | RPT-05 |
| GENDER | Beneficiaries who worked, and their person-days, by sex and PAA | RPT-06 |
| PAYMENT_SCHEDULE | One line per payee: location, person-days, rate, amount payable | RPT-07 |
| PAA_PAYMENTS | Payable amounts per PAA. Printed for one PAA, it is the PAA payment summary. | RPT-08, FR 3.1.15 |
| VILLAGE_PAYMENTS | Payable amounts per village | RPT-09 |
| MONTHLY_PAYMENTS | The month's regional payrolls and their status | FR 3.1.16 |
| COMPLETION | Completed, not completed and still running subprojects by sector | RPT-10 |
| CERTIFICATES | Completion certificates by PAA | RPT-11 |

Payment reports count the approved muster rolls of the month, at each roll's own rates. Households are paid through
their primary recipient, or their head when there is none, as the payroll does.

## Paying a payroll (CS-PW SRS FR 3.1.14, 3.1.17–3.1.19)

`generate_month_payroll` (FR 3.1.13) no longer sends the payroll straight to acceptance. Each line records in
`json_ext` the PAA it is paid from (`paa_id`, where most of it was earned) and what was earned in each PAA
(`paa_amounts`). The payroll then goes through these stages, held in `PwpPayrollBatch.status`:

| Status | What happens | Who | Action (`executePwp`) |
|--------|--------------|-----|------------------------|
| `PAA_REVIEW` | One `PwpPayrollReview` per PAA, for the lines paid from it, on flow `PWP_PAYROLL_APPROVAL` (step PAA, right 215010). The person who generated the payroll cannot sign. | PAA | `review_payroll_share` |
| `RETURNED` | A PAA returned its share or its list. TMU sends a share again, prepares a list again, or withdraws the payroll. | TMU | `resend_payroll_share`, `prepare_epayment_lists`, `withdraw_month_payroll` |
| `EPAYMENT` | Every PAA approved its share. TMU prepares one `PwpEpaymentList` per PAA: each line with the account `tasaf_payment` would pay it to. | TMU | `prepare_epayment_lists` |
| `EPAYMENT_REVIEW` | Each list is on flow `PWP_EPAYMENT_APPROVAL`: PAA review (215010), then PAA approval (215047) by a different officer. | PAA | `review_epayment_list` |
| `ACCEPTANCE` | Every list approved: openIMIS's payroll acceptance task is created, once. Once accepted (`APPROVE_FOR_PAYMENT`), the payroll is in its payment cycle's window and `tasaf_payment` pays it. | — | — |

Withdrawing (any status before `ACCEPTANCE`, with a reason) cancels the open reviews, soft-deletes the lines and the
payroll, deletes the batch and releases its muster rolls, so the month can be corrected and generated again.

`tasaf_payment` is reused, never changed. Its `eligible_accounts`, `accounts_of`, `benefits_on_a_paylist` and `mask`
decide and show accounts. Its settled `PaylistItem`s (`PROCESSED`) give the ELECTRONIC receipts. Without the module,
every line counts as one without an account.

`PwpPaymentReceipt` is a payment receipt note, numbered `PWP-RN-<year>-<000001>`, one per line:
- ELECTRONIC: issued when the payroll is read, for each transfer `tasaf_payment` has settled. This is idempotent.
- MANUAL: `record_manual_payments` (right 215048) records lines paid outside the electronic lists: committee members
  and service providers, households without an eligible account, and transfers returned unapplied. Each needs a
  channel (`Cash`, `Cheque`, `Bank transfer`, `Mobile money`), a reference and a date that is not in the future. The
  line is set `RECONCILED`. A line on a live electronic list cannot be recorded by hand.

Queries:
- `pwpPayroll(batchId)`: stage, PAA reviews and lists with their review steps, payment progress, history and the
  user's permissions.
- `pwpPayrollLines(batchId, paaId, payeeType, state, search, first, offset)`: `state` is `PAID`, `TO_RECORD` or
  `ELECTRONIC`.
- `pwpEpaymentList(id)`: a list with its lines.
- `pwpPaymentReceipts(batchId, paaId, ids, first, offset)`.
- `pwpPayrollPeriods` now gives each generated payroll its `batch_id`, `batch_status` and `stage`.

Scope: TMU (right 215012) sees every PAA of the payroll. Anyone else sees the PAAs in their area, and only those
PAAs' lines, totals and receipts. A payroll generated before migration 0033 has no PAA reviews and no PAA on its
lines: TMU sees it whole, others do not see its lines. The Hub lists payroll shares and lists awaiting the user's
signature, returned payrolls, lists to prepare and payments to record.

Rights: 215047 `gql_pwp_epayment_approve_perms` approves electronic lists, and 215048 `gql_pwp_payment_record_perms`
records payments. Administrators grant them to roles. Migration 0033 adds the models, sets existing batches to
`ACCEPTANCE` and seeds both flows.

## Payment reconciliation (CS-PW SRS FR 3.1.20, 3.1.21)

`reconciliation.py` reconciles each line of an accepted payroll. **Due** is the line's amount. **Paid** is what its
receipts cover (`PwpPaymentReceipt.covers`: a settled transfer covers the whole line, because the provider's charge is
not a shortfall; a payment by hand covers what was paid), less the shortfall of any approved underpaid case on a line
recorded paid. **Outstanding** is due minus paid. Every line has one state: `PAID`, `UNDERPAID`, `UNPAID`,
`UNDER_REVIEW`, `ELECTRONIC` (on a live list, not reported yet), `RETURNED` (unapplied by the provider), `OUTSTANDING`
or `NOT_ACCEPTED`. The payroll page's Payment tab, the Reconciliation tab, the payroll totals and the report all use
these same figures.

- **Unpaid and underpaid cases** (`PwpPaymentCase`; right 215050 `gql_pwp_payment_case_perms`):
  - `record_payment_case` records a line as `UNPAID` (nothing received; only on a line not recorded paid) or
    `UNDERPAID`, with a reason from `pwp_payment_case_reasons` (`OTHER` needs a note).
  - On a line recorded paid, an underpaid case gives what the payee actually received (`paid_before`).
  - Otherwise an underpaid case is a part payment by hand, with channel, reference and date; it gets a manual receipt
    for that amount once approved.
  - A line has at most one open case (database constraint). A line on a live electronic list cannot have a case until
    the payment module reports on it.
- **Review:** cases go through the approval engine, flow `PWP_PAYMENT_CASE_APPROVAL`: PAA review (215010), then TMU
  review (215011), with requester ≠ approver.
  - `review_payment_case` needs right 215049 `gql_pwp_reconciliation_perms`.
  - A returned case is corrected and sent again by its maker (`resubmit_payment_case`).
  - The maker can cancel a case that is in review or returned (`cancel_payment_case`), giving a reason.
- **Paying the balance:** `record_manual_payments` now pays each line's outstanding amount.
  - That covers lines never paid, and the balance of an approved underpaid case, even on a line paid electronically.
  - It refuses lines with a case under review or on a live electronic list.
  - It resolves the line's approved cases (`RESOLVED`).
- **Report (FR 3.1.21):** `SUBPROJECT_RECONCILIATION` (Reports, needs 215049 as well as 215001), for a month.
  - It gives each subproject's due, paid electronically, paid by hand, underpaid, unpaid, under review, awaiting payment
    and outstanding amounts, with a summary of cases by reason.
  - A line earned on several subprojects is split by what was earned on each muster roll.
- **Migration 0034:**
  - A receipt now belongs to a line by foreign key, so a line can have several receipts; an electronic receipt stays
    unique per paylist item.
  - Existing receipts get `covers` filled in.
  - The new case flow is seeded.
