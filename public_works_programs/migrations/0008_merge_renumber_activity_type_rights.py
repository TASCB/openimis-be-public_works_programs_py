"""Merge the activity / pay sheet line with the Public Works registration line, and move the activity type rights.

Both lines used 215012 and 215013: activity type create/update on one, PWP payroll and PWP settings on the other.
The PWP workflow keeps 215012/215013; activity type create/update/delete move to 215015/215016/215017.

On databases where 0004_grant_activity_rights already ran with the old codes, every role holding an old activity
type right gets the matching new one, and the old codes are taken away from the roles 0004 gave them to (those
holding 209002 project create), so they do not keep PWP payroll / settings by accident.
"""
from django.db import migrations

MOVES = [
    # (old activity type right, new activity type right)
    (215012, 215015),
    (215013, 215016),
    (215014, 215017),
]
# 0004 granted the activity type rights to the roles holding this right
ACTIVITY_TYPE_REFERENCE_RIGHT = 209002


def move(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for old, new in MOVES:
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
                [new, old, new],
            )
        cursor.execute(
            """
            DELETE FROM "tblRoleRight"
            WHERE "RightID" = ANY(%s)
              AND "RoleID" IN (
                  SELECT "RoleID" FROM "tblRoleRight"
                  WHERE "RightID" = %s AND "ValidityTo" IS NULL
              )
            """,
            [[old for old, _ in MOVES], ACTIVITY_TYPE_REFERENCE_RIGHT],
        )


def unmove(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for old, new in MOVES:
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
                [old, new, old],
            )
        cursor.execute('DELETE FROM "tblRoleRight" WHERE "RightID" = ANY(%s)', [[new for _, new in MOVES]])


class Migration(migrations.Migration):

    dependencies = [
        ('public_works_programs', '0006_grant_pay_sheet_rights'),
        ('public_works_programs', '0007_programme_registration_districts'),
    ]

    operations = [migrations.RunPython(move, unmove)]
