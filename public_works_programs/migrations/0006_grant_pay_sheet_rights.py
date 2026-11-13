"""Grant the pay sheet rights to the roles that already work with projects.

* 215031 pay sheet search                          <- 209001 project search
* 215032 prepare / recalculate / submit / delete   <- 209003 project update
* 215033 approve / reject                          <- 209003 project update
* 215034 mark as paid                              <- 209003 project update

Whoever prepared a sheet can never approve it, whatever rights they hold. To separate the duties further,
take 215033 or 215034 away from a role in the role administration.
"""
from django.db import migrations

GRANTS = [
    # (new right, reference right)
    (215031, 209001),
    (215032, 209003),
    (215033, 209003),
    (215034, 209003),
]


def grant(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for right, reference in GRANTS:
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
                [right, reference, right],
            )


def revoke(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute('DELETE FROM "tblRoleRight" WHERE "RightID" = ANY(%s)', [[right for right, _ in GRANTS]])


class Migration(migrations.Migration):

    dependencies = [
        ('public_works_programs', '0005_pay_sheets'),
    ]

    operations = [migrations.RunPython(grant, revoke)]
