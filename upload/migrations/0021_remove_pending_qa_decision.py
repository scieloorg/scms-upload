from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("upload", "0020_remove_article_states_from_package"),
    ]

    operations = [
        migrations.AlterField(
            model_name="package",
            name="qa_decision",
            field=models.CharField(
                blank=True,
                choices=[
                    ("depublished", "Depublish"),
                    ("pending-correction", "Request correction"),
                    ("ready-to-preview", "Publish on QA website"),
                    ("ready-to-publish", "Publish in Production"),
                ],
                max_length=32,
                null=True,
                verbose_name="Quality analysis decision",
            ),
        ),
        migrations.AlterField(
            model_name="package",
            name="status",
            field=models.CharField(
                choices=[
                    ("submitted", "Submitted"),
                    ("enqueued-for-validation", "Processing"),
                    ("validated-with-errors", "Validation issues found"),
                    ("pending-correction", "Awaiting corrections"),
                    ("unexpected", "Unexpected submission"),
                    ("ready-to-preview", "Publication on QA website authorized"),
                    ("preview", "Published in QA"),
                    ("ready-to-publish", "Publication in Production authorized"),
                    ("published", "Published in Production"),
                    ("archived", "Archived"),
                ],
                default="enqueued-for-validation",
                max_length=32,
                verbose_name="Status",
            ),
        ),
    ]
