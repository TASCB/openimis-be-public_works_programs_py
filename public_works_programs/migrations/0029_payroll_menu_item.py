"""Attendance and payroll as two pages: the Public Works menu's "Attendance & payroll" becomes "Attendance", and
"Payroll" follows it."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
ATTENDANCE = 'publicWorksPrograms.musterRolls'
PAYROLL = {'id': 'publicWorksPrograms.payrolls', 'name': 'Payroll', 'position': 3.25}


def change(rename_to, add):
    def run(config):
        result = copy.deepcopy(config)
        for menu in result.get('menus') or []:
            if menu.get('id') != MENU_ID:
                continue
            entries = [entry for entry in menu.get('submenus', []) if entry.get('id') != PAYROLL['id']]
            for entry in entries:
                if entry.get('id') == ATTENDANCE:
                    entry['name'] = rename_to
            if add:
                entries.append(dict(PAYROLL))
            menu['submenus'] = sorted(entries, key=lambda entry: entry.get('position') or 0)
        return result
    return run


def apply(update):
    def run(apps, schema_editor):
        Configuration = apps.get_model('core', 'ModuleConfiguration')
        for record in Configuration.objects.using(schema_editor.connection.alias).filter(module='fe-core', layer='fe'):
            original = json.loads(record.config)
            updated = update(original)
            if updated != original:
                Configuration.objects.using(schema_editor.connection.alias).filter(pk=record.pk).update(
                    config=json.dumps(updated))
    return run


class Migration(migrations.Migration):
    dependencies = [('public_works_programs', '0028_month_payrolls')]
    operations = [migrations.RunPython(apply(change('Attendance', True)),
                                       apply(change('Attendance & payroll', False)))]
