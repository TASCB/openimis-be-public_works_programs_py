"""Grant the work attendance rights (215001-215004).

The Public Works menu entries for attendance are gated on these rights, and
core no longer assigns rights through migrations, so without this grant nobody
sees them. They go to exactly the roles that already hold the project search
right (209001): whoever may browse public works projects may work with their
attendance.
"""
from django.db import migrations

WORK_ATTENDANCE_RIGHTS = [215001, 215002, 215003, 215004]
REFERENCE_RIGHT = 209001  # project search


def grant(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for right in WORK_ATTENDANCE_RIGHTS:
            cursor.execute(
                """
                INSERT INTO "tblRoleRight" ("RoleID", "RightID", "ValidityFrom", "AuditUserId")
                SELECT DISTINCT rr."RoleID", %s, NOW(), 1
                FROM "tblRoleRight" rr
                WHERE rr."RightID" = %s
                  AND rr."ValidityTo" IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM "tblRoleRight" x
                      WHERE x."RoleID" = rr."RoleID" AND x."RightID" = %s
                        AND x."ValidityTo" IS NULL
                  )
                """,
                [right, REFERENCE_RIGHT, right],
            )


def revoke(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            'DELETE FROM "tblRoleRight" WHERE "RightID" = ANY(%s)', [WORK_ATTENDANCE_RIGHTS],
        )


class Migration(migrations.Migration):

    dependencies = [
        ('public_works_programs', '0001_initial'),
    ]

    operations = [migrations.RunPython(grant, revoke)]
