"""Public Works menu in the order of the work: Programs, Programme locations, Subprojects, Attendance & payroll,
then settings. The older project / work-attendance path is retired (decision of 25 Nov 2026), so its entries leave
the menu; the reverse puts them back where they were."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
SUBPROJECTS = {'id': 'publicWorksPrograms.subprojects', 'name': 'Subprojects', 'position': 1}
WORKSPACE = 'publicWorksPrograms.workspace'
RETIRED = {
    'publicWorksPrograms.projects': 1,
    'publicWorksPrograms.projectActivities': 3,
    'publicWorksPrograms.activityTypes': 4,
    'publicWorksPrograms.workAttendances': 5,
}


def _menu(config):
    return next((item for item in config.get('menus') or [] if item.get('id') == MENU_ID), None)


def forwards(config):
    result = copy.deepcopy(config)
    menu = _menu(result)
    if menu is None:
        return result
    submenus = [entry for entry in menu.get('submenus', []) if entry.get('id') not in RETIRED]
    if not any(entry.get('id') == SUBPROJECTS['id'] for entry in submenus):
        submenus.append(dict(SUBPROJECTS))
    for entry in submenus:
        if entry.get('id') == WORKSPACE:
            entry.update(position=2, name='Attendance & payroll')
    menu['submenus'] = sorted(submenus, key=lambda entry: entry.get('position') or 0)
    return result


def backwards(config):
    result = copy.deepcopy(config)
    menu = _menu(result)
    if menu is None:
        return result
    submenus = [entry for entry in menu.get('submenus', []) if entry.get('id') != SUBPROJECTS['id']]
    present = {entry.get('id') for entry in submenus}
    submenus += [{'position': position, 'id': entry_id} for entry_id, position in RETIRED.items() if entry_id not in present]
    for entry in submenus:
        if entry.get('id') == WORKSPACE:
            entry['position'] = 7
            entry.pop('name', None)
    menu['submenus'] = sorted(submenus, key=lambda entry: entry.get('position') or 0)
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
    dependencies = [('public_works_programs', '0012_spd_participants')]
    operations = [migrations.RunPython(apply(forwards), apply(backwards))]
