from django.db import migrations
from django.db.models import Count


def merge_duplicated_tocs(apps, schema_editor):
    """
    Mantém um TOC por fascículo (o mais antigo), com as seções de todos.

    Etapa anterior à restrição de unicidade, em migração separada, pois o
    PostgreSQL não altera a tabela na mesma transação que apaga registros.
    """
    TOC = apps.get_model("issue", "TOC")
    TocSection = apps.get_model("issue", "TocSection")

    duplicated = (
        TOC.objects.filter(issue__isnull=False)
        .order_by()
        .values("issue_id")
        .annotate(total=Count("id"))
        .filter(total__gt=1)
        .values_list("issue_id", flat=True)
    )
    for issue_id in list(duplicated):
        kept, *others = TOC.objects.filter(issue_id=issue_id).order_by("id")
        for toc in others:
            for item in TocSection.objects.filter(toc_id=toc.id).order_by("id"):
                if TocSection.objects.filter(
                    toc_id=kept.id, group=item.group, section_id=item.section_id
                ).exists():
                    continue
                TocSection.objects.filter(id=item.id).update(toc_id=kept.id)
            if toc.ordered and not kept.ordered:
                kept.ordered = True
                TOC.objects.filter(id=kept.id).update(ordered=True)
            # apaga também as seções repetidas, que não foram transferidas
            toc.delete()


class Migration(migrations.Migration):

    dependencies = [
        ("issue", "0005_alter_tocsection_group"),
    ]

    operations = [
        migrations.RunPython(merge_duplicated_tocs, migrations.RunPython.noop),
    ]
