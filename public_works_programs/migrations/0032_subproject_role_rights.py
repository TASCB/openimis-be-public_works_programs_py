"""Public Works rights for the PAA roles that SRS FR 3.1.6-3.1.9 name, a starting point that an administrator
changes in the role editor.

- PAA Data Entry Clerk: captures and edits subproject data sheets (FR 3.1.6), sees and registers CMCs and LSPs
  (FR 3.1.9).
- PSSNC (stored as role "PSSC") and PSSNA: capture and edit (FR 3.1.6), see subprojects, CMCs and LSPs (FR 3.1.7)
  and sign the PAA review step (FR 3.1.8).
- TMO: the same, signing the TMU review step instead.

The roles TMO, PSSC and PSSNA come from access_request; the clerk role is created here when missing.
core.utils.insert_role_right_for_system does nothing in this core version, so RoleRight rows are written here directly.
Going back removes only grants this migration made, and the clerk role when it holds no other rights
and no user has it.
"""
import uuid

from django.db import migrations

CLERK = 'PAA Data Entry Clerk'
SPD_SEARCH, SPD_CAPTURE, SPD_UPDATE = 215040, 215041, 215042
CMC_SEARCH, CMC_REGISTER, LSP_SEARCH, LSP_REGISTER = 215043, 215044, 215045, 215046
PAA_REVIEW, TMU_REVIEW = 215010, 215011

GRANTS = {
    CLERK: [SPD_SEARCH, SPD_CAPTURE, SPD_UPDATE, CMC_SEARCH, CMC_REGISTER, LSP_SEARCH, LSP_REGISTER],
    'PSSC': [SPD_SEARCH, SPD_CAPTURE, SPD_UPDATE, CMC_SEARCH, LSP_SEARCH, PAA_REVIEW],
    'PSSNA': [SPD_SEARCH, SPD_CAPTURE, SPD_UPDATE, CMC_SEARCH, LSP_SEARCH, PAA_REVIEW],
    'TMO': [SPD_SEARCH, SPD_CAPTURE, SPD_UPDATE, CMC_SEARCH, LSP_SEARCH, TMU_REVIEW],
}


def _role(Role, name):
    return Role.objects.filter(name=name, validity_to__isnull=True).first()


def grant(apps, schema_editor):
    Role = apps.get_model('core', 'Role')
    RoleRight = apps.get_model('core', 'RoleRight')
    for name, rights in GRANTS.items():
        role = _role(Role, name)
        if role is None and name == CLERK:
            role = Role.objects.create(name=CLERK, uuid=str(uuid.uuid4()), is_system=0, is_blocked=False,
                                       audit_user_id=1)
        if role is None:
            continue  # the PAA roles are seeded by access_request; a database without them has nothing to grant
        for right_id in rights:
            if not RoleRight.objects.filter(role=role, right_id=right_id, validity_to__isnull=True).exists():
                RoleRight.objects.create(role=role, right_id=right_id, audit_user_id=1)


def revoke(apps, schema_editor):
    Role = apps.get_model('core', 'Role')
    RoleRight = apps.get_model('core', 'RoleRight')
    UserRole = apps.get_model('core', 'UserRole')
    for name, rights in GRANTS.items():
        role = _role(Role, name)
        if role is None:
            continue
        RoleRight.objects.filter(role=role, right_id__in=rights).delete()
        if name == CLERK and not RoleRight.objects.filter(role=role).exists() \
                and not UserRole.objects.filter(role=role).exists():
            role.delete()


class Migration(migrations.Migration):
    dependencies = [
        ('public_works_programs', '0031_committees_menu_item'),
        ('core', '__first__'),
    ]
    operations = [migrations.RunPython(grant, revoke)]
