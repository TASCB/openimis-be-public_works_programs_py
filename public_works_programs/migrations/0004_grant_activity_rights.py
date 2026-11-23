"""Grant the activity rights to the roles that already work with projects.

core no longer assigns rights through migrations, so without this grant nobody (except superusers) sees the
new menu entries. Each new right goes to exactly the roles holding the matching social_protection project right:

* 215021 project activity search            <- 209001 project search
* 215022-215024 project activity c/u/d      <- 209003 project update
* 215015-215017 activity type c/u/d         <- 209002 project create
* 208001 activity type search (social_protection's own right, needed by the project form's activity picker)
                                            <- 209001 project search
"""
from django.db import migrations

GRANTS = [
    # (new right, reference right)
    (215021, 209001),
    (215022, 209003),
    (215023, 209003),
    (215024, 209003),
    (215015, 209002),
    (215016, 209002),
    (215017, 209002),
    (208001, 209001),
]
# 208001 belongs to social_protection: never revoke it here
REVOCABLE = [right for right, _ in GRANTS if right != 208001]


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
        cursor.execute('DELETE FROM "tblRoleRight" WHERE "RightID" = ANY(%s)', [REVOCABLE])


class Migration(migrations.Migration):

    dependencies = [
        ('public_works_programs', '0003_project_activities'),
    ]

    operations = [migrations.RunPython(grant, revoke)]
