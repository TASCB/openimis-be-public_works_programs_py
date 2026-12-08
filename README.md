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
  month's. Person-days and amounts paid to date come from approved and paid muster rolls.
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
