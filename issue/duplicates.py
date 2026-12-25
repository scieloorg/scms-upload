"""
Duplicados de Issue: mesmos journal, volume, number e supplement
(unique_together não os impede quando algum desses campos é NULL)
"""

from django.db.models import Count

ISSUE_KEY_FIELDS = ("journal", "volume", "number", "supplement")


def get_duplicates(Issue, journal=None):
    """Grupos ({campos da identidade, count}) com mais de um Issue"""
    queryset = Issue._base_manager.all()
    if journal:
        queryset = queryset.filter(journal=journal)
    return (
        queryset.values(*ISSUE_KEY_FIELDS)
        .annotate(count=Count("id"))
        .filter(count__gt=1)
        .order_by()
    )


def get_group(Issue, duplicated_issue_data):
    """Issues de um grupo de duplicados, o mais recente primeiro"""
    params = {k: duplicated_issue_data.get(k) for k in ISSUE_KEY_FIELDS}
    return Issue._base_manager.filter(**params).order_by("-updated", "-id")


def merge_issue_into(Issue, keep, duplicated):
    """
    Transfere para keep tudo o que aponta para duplicated (Article,
    IssueProc, TOC, Package, ...) e apaga duplicated
    """
    for relation in Issue._meta.related_objects:
        if relation.many_to_many:
            continue
        name = relation.field.name
        relation.related_model._base_manager.filter(**{name: duplicated}).update(
            **{name: keep}
        )
    duplicated.delete()

