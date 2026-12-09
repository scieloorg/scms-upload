from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("upload", "0021_remove_pending_qa_decision"),
    ]

    operations = [
        migrations.AddField(
            model_name="package",
            name="xml_review_closed_for_resubmission",
            field=models.BooleanField(default=False),
        ),
    ]
