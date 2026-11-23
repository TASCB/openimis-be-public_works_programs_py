import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def copy_settings(apps, schema_editor):
    alias = schema_editor.connection.alias
    Programme = apps.get_model('public_works_programs', 'PwpProgramme')
    Wage = apps.get_model('public_works_programs', 'PwpWageSettings')
    Days = apps.get_model('public_works_programs', 'PwpWorkingDaySettings')
    Muster = apps.get_model('public_works_programs', 'PwpMuster')
    for programme in Programme.objects.using(alias).iterator():
        Wage.objects.using(alias).create(programme_id=programme.pk, created_by_id=programme.created_by_id,
                                         daily_wage=programme.daily_wage)
        Days.objects.using(alias).create(programme_id=programme.pk, created_by_id=programme.created_by_id,
            maximum_monthly_days=programme.maximum_monthly_days, maximum_total_days=programme.maximum_total_days)
        Muster.objects.using(alias).filter(spd__programme_id=programme.pk).update(
            maximum_monthly_days=programme.maximum_monthly_days, maximum_total_days=programme.maximum_total_days)


def restore_settings(apps, schema_editor):
    alias = schema_editor.connection.alias
    Programme = apps.get_model('public_works_programs', 'PwpProgramme')
    Wage = apps.get_model('public_works_programs', 'PwpWageSettings')
    Days = apps.get_model('public_works_programs', 'PwpWorkingDaySettings')
    for programme in Programme.objects.using(alias).iterator():
        wage = Wage.objects.using(alias).filter(programme_id=programme.pk).first()
        days = Days.objects.using(alias).filter(programme_id=programme.pk).first()
        Programme.objects.using(alias).filter(pk=programme.pk).update(
            daily_wage=wage.daily_wage if wage else 0,
            maximum_monthly_days=days.maximum_monthly_days if days else 20,
            maximum_total_days=days.maximum_total_days if days else 180)


def flush_constraints(apps, schema_editor):
    # PostgreSQL cannot alter a table while deferred FK trigger events remain.
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def audit_fields():
    return [
        ('id', models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
        ('created_at', models.DateTimeField(auto_now_add=True)),
        ('updated_at', models.DateTimeField(auto_now=True)),
        ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
    ]


class Migration(migrations.Migration):
    dependencies = [('public_works_programs', '0003_pwp_administrator_rights')]
    operations = [
        migrations.CreateModel(name='PwpWageSettings', fields=audit_fields() + [
            ('programme', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='wage_settings', to='public_works_programs.pwpprogramme')),
            ('daily_wage', models.DecimalField(max_digits=18, decimal_places=2)),
        ]),
        migrations.CreateModel(name='PwpWorkingDaySettings', fields=audit_fields() + [
            ('programme', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='working_day_settings', to='public_works_programs.pwpprogramme')),
            ('maximum_monthly_days', models.PositiveSmallIntegerField()),
            ('maximum_total_days', models.PositiveSmallIntegerField()),
        ]),
        migrations.AddField(model_name='pwpmuster', name='maximum_monthly_days', field=models.PositiveSmallIntegerField(null=True)),
        migrations.AddField(model_name='pwpmuster', name='maximum_total_days', field=models.PositiveSmallIntegerField(null=True)),
        # A temporary nullable field lets Django reverse the removal before restoring data.
        migrations.AlterField(model_name='pwpprogramme', name='daily_wage', field=models.DecimalField(max_digits=18, decimal_places=2, null=True)),
        migrations.RunPython(copy_settings, restore_settings),
        migrations.RunPython(flush_constraints, flush_constraints),
        migrations.AlterField(model_name='pwpmuster', name='maximum_monthly_days', field=models.PositiveSmallIntegerField()),
        migrations.AlterField(model_name='pwpmuster', name='maximum_total_days', field=models.PositiveSmallIntegerField()),
        migrations.RemoveField(model_name='pwpprogramme', name='daily_wage'),
        migrations.RemoveField(model_name='pwpprogramme', name='maximum_monthly_days'),
        migrations.RemoveField(model_name='pwpprogramme', name='maximum_total_days'),
    ]
