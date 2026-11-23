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
