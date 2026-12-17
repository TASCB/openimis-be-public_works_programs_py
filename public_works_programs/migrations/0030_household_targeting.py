from django.db import migrations, models


class Migration(migrations.Migration):
    """How a household was enrolled (targeted above the PMT cut-off, or self-targeted); a self-targeted household
    may have no PMT score."""

    dependencies = [('public_works_programs', '0029_payroll_menu_item')]

    operations = [
        migrations.AddField(
            model_name='pwphousehold',
            name='targeting',
            field=models.CharField(choices=[('PCT_TARGETED', 'Targeted, not enrolled in PCT'),
                                            ('SELF_TARGETED', 'Self-targeted')],
                                   default='PCT_TARGETED', max_length=16),
        ),
        migrations.AlterField(model_name='pwphousehold', name='pmt_score',
                              field=models.DecimalField(blank=True, decimal_places=6, max_digits=12, null=True)),
        migrations.AlterField(model_name='pwphousehold', name='cutoff_used',
                              field=models.DecimalField(blank=True, decimal_places=4, max_digits=8, null=True)),
    ]
