from django.db import migrations
from django.db.models import Count


def merge_duplicated_subjects(apps, schema_editor):
    """
    Mantém um Subject por código (o mais antigo), associado aos periódicos
    de todos os repetidos.

    Etapa anterior à restrição de unicidade, em migração separada, pois o
    PostgreSQL não altera a tabela na mesma transação que apaga registros.
    """
    Journal = apps.get_model("journal", "Journal")
    Subject = apps.get_model("journal", "Subject")
    JournalSubject = Journal.subject.through

    # sem código não há como identificar repetidos
    Subject.objects.filter(code="").update(code=None)

    duplicated = (
        Subject.objects.filter(code__isnull=False)
        .order_by()
        .values("code")
        .annotate(total=Count("id"))
        .filter(total__gt=1)
        .values_list("code", flat=True)
    )
    for code in list(duplicated):
        kept, *others = Subject.objects.filter(code=code).order_by("id")
        for subject in others:
            journal_ids = JournalSubject.objects.filter(
                subject_id=subject.id
            ).values_list("journal_id", flat=True)
            for journal_id in list(journal_ids):
                JournalSubject.objects.get_or_create(
                    journal_id=journal_id, subject_id=kept.id
                )
            subject.delete()


class Migration(migrations.Migration):

    dependencies = [
        ("journal", "0016_update_journal_acron_from_journal_proc"),
    ]

    operations = [
        migrations.RunPython(merge_duplicated_subjects, migrations.RunPython.noop),
    ]
