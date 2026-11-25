"""Programme operating locations under maker-checker.

- PwpProgramme.operating_locations: where a programme operates, as last approved. Households are registered only there.
- PwpLocationChange: a proposed set of locations, approved or returned by a user other than the one who proposed it.
- Existing programmes keep registering where they did: their registration districts (or else their location) become
  their first approved operating locations.
- Rights 215007 (propose locations) and 215008 (approve locations) for the administrator role, and a
  "Programme locations" entry in the Public Works menu of installations with a frontend menu allowlist.
"""
import copy
import json
import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from core.utils import insert_role_right_for_system, remove_role_right_for_system

RIGHTS = [215007, 215008]
MENU_ID = 'PublicWorksMainMenu'
ENTRY = {'id': 'publicWorksPrograms.programmeLocations', 'name': 'Programme locations'}
AFTER = 'socialProtection.benefitPlans'


def add_menu_entry(config):
    result = copy.deepcopy(config)
    menu = next((item for item in result.get('menus') or [] if item.get('id') == MENU_ID), None)
    if menu is None:
        return result
    submenus = menu.setdefault('submenus', [])
    if any(entry.get('id') == ENTRY['id'] for entry in submenus):
        return result
    positions = sorted(entry.get('position') or 0 for entry in submenus)
    anchor = next((entry.get('position') for entry in submenus if entry.get('id') == AFTER), None)
    if anchor is None:
        position = (positions[-1] if positions else 0) + 1
        index = len(submenus)
    else:
        following = [value for value in positions if value > anchor]
        position = (anchor + following[0]) / 2 if following else anchor + 1
        index = next(i for i, entry in enumerate(submenus) if entry.get('id') == AFTER) + 1
    # fe-core reads positions with `position || null` and drops null ones, so a position may never be 0
    submenus.insert(index, dict(ENTRY, position=position or 0.25))
    return result


def remove_menu_entry(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID:
            menu['submenus'] = [entry for entry in menu.get('submenus', []) if entry.get('id') != ENTRY['id']]
    return result


def change_menus(change):
    def run(apps, schema_editor):
        Configuration = apps.get_model('core', 'ModuleConfiguration')
        for record in Configuration.objects.using(schema_editor.connection.alias).filter(module='fe-core', layer='fe'):
            original = json.loads(record.config)
            updated = change(original)
            if updated != original:
                Configuration.objects.using(schema_editor.connection.alias).filter(pk=record.pk).update(
                    config=json.dumps(updated))
    return run


def seed_operating_locations(apps, schema_editor):
    Programme = apps.get_model('public_works_programs', 'PwpProgramme')
    for programme in Programme.objects.all():
        districts = list(programme.registration_districts.all())
        if districts:
            programme.operating_locations.set(districts)
        elif programme.location_id:
            programme.operating_locations.set([programme.location_id])


def add_rights(apps, schema_editor):
    for right in RIGHTS:
        insert_role_right_for_system(64, right, apps)


def remove_rights(apps, schema_editor):
    for right in RIGHTS:
        remove_role_right_for_system(64, right, apps)


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('public_works_programs', '0009_public_works_programs_menu_item'),
    ]

    operations = [
        migrations.AddField(
            model_name='pwpprogramme',
            name='operating_locations',
            field=models.ManyToManyField(blank=True, related_name='+', to='location.location'),
        ),
        migrations.CreateModel(
            name='PwpLocationChange',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('previous_location_ids', models.JSONField(blank=True, default=list)),
                ('note', models.TextField(blank=True)),
                ('status', models.CharField(choices=[('PENDING', 'Pending review'), ('APPROVED', 'Approved'),
                                                     ('RETURNED', 'Returned'), ('WITHDRAWN', 'Withdrawn')],
                                            default='PENDING', max_length=16)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('review_comment', models.TextField(blank=True)),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+',
                                                 to=settings.AUTH_USER_MODEL)),
                ('locations', models.ManyToManyField(blank=True, related_name='+', to='location.location')),
                ('programme', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                                related_name='location_changes',
                                                to='public_works_programs.pwpprogramme')),
                ('reviewed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                  related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddConstraint(
            model_name='pwplocationchange',
            constraint=models.UniqueConstraint(condition=models.Q(('status', 'PENDING')), fields=('programme',),
                                               name='pwp_one_pending_location_change'),
        ),
        migrations.RunPython(seed_operating_locations, migrations.RunPython.noop),
        migrations.RunPython(add_rights, remove_rights),
        migrations.RunPython(change_menus(add_menu_entry), change_menus(remove_menu_entry)),
    ]
