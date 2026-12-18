
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import uuid


def receipt_covers(apps, schema_editor):
    """Receipts issued before receipts could be partial covered their whole line."""
    Receipt = apps.get_model("public_works_programs", "PwpPaymentReceipt")
    for receipt in Receipt.objects.select_related("benefit"):
        receipt.covers = receipt.benefit.amount if receipt.method == "ELECTRONIC" else receipt.amount
        receipt.save(update_fields=["covers"])


def seed_flows(apps, schema_editor):
    from public_works_programs.approvals import seed_flows as seed
    seed(apps, schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        ('payroll', '0022_alter_csvreconciliationupload_user_created_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('location', '0019_alter_location_code'),
        ('public_works_programs', '0033_payroll_payment_reviews'),
    ]

    operations = [
        migrations.AddField(
            model_name='pwppaymentreceipt',
            name='covers',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=18),
        ),
        migrations.AlterField(
            model_name='pwppaymentreceipt',
            name='benefit',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='pwp_receipts', to='payroll.benefitconsumption'),
        ),
        migrations.AlterField(
            model_name='pwppaymentreceipt',
            name='paylist_item',
            field=models.UUIDField(blank=True, null=True, unique=True),
        ),
        migrations.CreateModel(
            name='PwpPaymentCase',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('kind', models.CharField(max_length=12)),
                ('status', models.CharField(default='IN_REVIEW', max_length=24)),
                ('approval_request', models.UUIDField(blank=True, null=True)),
                ('amount_due', models.DecimalField(decimal_places=2, max_digits=18)),
                ('amount_paid', models.DecimalField(decimal_places=2, default=0, max_digits=18)),
                ('shortfall', models.DecimalField(decimal_places=2, max_digits=18)),
                ('paid_before', models.BooleanField(default=False)),
                ('reason', models.CharField(max_length=32)),
                ('note', models.TextField(blank=True, default='')),
                ('reference', models.CharField(blank=True, default='', max_length=100)),
                ('paid_on', models.DateField(blank=True, null=True)),
                ('channel', models.CharField(blank=True, default='', max_length=100)),
                ('resolved_at', models.DateTimeField(blank=True, null=True)),
                ('batch', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='payment_cases', to='public_works_programs.pwppayrollbatch')),
                ('benefit', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='pwp_payment_cases', to='payroll.benefitconsumption')),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('paa', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='location.location')),
                ('receipt', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='public_works_programs.pwppaymentreceipt')),
            ],
        ),
        migrations.AddConstraint(
            model_name='pwppaymentcase',
            constraint=models.UniqueConstraint(condition=models.Q(('status__in', ('IN_REVIEW', 'RETURNED', 'APPROVED'))), fields=('benefit',), name='pwp_one_open_payment_case_per_line'),
        ),
        migrations.RunPython(receipt_covers, migrations.RunPython.noop),
        migrations.RunPython(seed_flows, migrations.RunPython.noop),
    ]
