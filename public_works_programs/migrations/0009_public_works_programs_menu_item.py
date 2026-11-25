"""Show Programs (the benefit plan list) at the top of the Public Works menu.

Installations with an explicit frontend menu allowlist (fe-core `menus`) only show listed entries; an entry may
reuse another module's menu item under a new name, as the Programs menu already does.
"""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
ENTRY = {'id': 'socialProtection.benefitPlans', 'name': 'Programs'}


def add_programs_entry(config):
    result = copy.deepcopy(config)
    menu = next((item for item in result.get('menus') or [] if item.get('id') == MENU_ID), None)
    if menu is None:
        return result
    submenus = menu.setdefault('submenus', [])
    if any(entry.get('id') == ENTRY['id'] for entry in submenus):
        return result
    first = min((entry.get('position', 0) for entry in submenus), default=1)
    # fe-core reads positions with `position || null` and drops null ones, so a position may never be 0
    position = first - 0.5
    submenus.insert(0, dict(ENTRY, position=position if position != 0 else -0.5))
    return result


def remove_programs_entry(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID:
            menu['submenus'] = [entry for entry in menu.get('submenus', [])
                                if not (entry.get('id') == ENTRY['id'] and entry.get('name') == ENTRY['name'])]
    return result


def apply(change):
    def run(apps, schema_editor):
        Configuration = apps.get_model('core', 'ModuleConfiguration')
        for record in Configuration.objects.using(schema_editor.connection.alias).filter(module='fe-core', layer='fe'):
            original = json.loads(record.config)
            updated = change(original)
            if updated != original:
                Configuration.objects.using(schema_editor.connection.alias).filter(pk=record.pk).update(
                    config=json.dumps(updated))
    return run


class Migration(migrations.Migration):
    dependencies = [('public_works_programs', '0008_merge_renumber_activity_type_rights')]
    operations = [migrations.RunPython(apply(add_programs_entry), apply(remove_programs_entry))]
