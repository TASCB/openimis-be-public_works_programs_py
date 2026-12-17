from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """One payroll per programme and month, covering every location (was one per region and month)."""

    dependencies = [
        ('location', '0019_alter_location_code'),
        ('public_works_programs', '0027_spd_data_sheet'),
    ]

    operations = [
        migrations.RemoveConstraint(model_name='pwppayrollbatch', name='pwp_one_payroll_per_region_month'),
        migrations.AlterField(
            model_name='pwppayrollbatch',
            name='region',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name='+', to='location.location'),
        ),
        migrations.AddConstraint(
            model_name='pwppayrollbatch',
            constraint=models.UniqueConstraint(fields=('programme', 'year', 'month'), name='pwp_one_payroll_per_month'),
        ),
    ]
