"""Every lesson belongs to a billing month (S6-API-06).

``open_month`` always set it; rows left empty (none are expected) get the
first day of the month of their planned date before the column becomes
required, in the history table too.
"""

from django.db import migrations, models
from django.db.models import F
from django.db.models.functions import TruncMonth


def fill_billing_month(apps, schema_editor):
    for name in ("Lesson", "HistoricalLesson"):
        model = apps.get_model("attendance", name)
        model._base_manager.filter(billing_month__isnull=True).update(
            billing_month=TruncMonth(F("date"), output_field=models.DateField())
        )


class Migration(migrations.Migration):
    dependencies = [
        ("attendance", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(fill_billing_month, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="historicallesson",
            name="billing_month",
            field=models.DateField(verbose_name="billing month"),
        ),
        migrations.AlterField(
            model_name="lesson",
            name="billing_month",
            field=models.DateField(verbose_name="billing month"),
        ),
    ]
