from datetime import date

from django.apps import apps
from django.utils import timezone

from article import choices
from collection import choices as collection_choices
from collection.models import Collection
from journal.models import JournalCollection
from package.choices import PKG_ORIGIN_MIGRATION
from team.authorization import get_user_permission_journal_ids
from upload.flow_checks import get_publication_operation_name
from team.models import CollectionTeamMember, TeamRole


PUBLIC_WEBPAGE_PURPOSES = (
    choices.ARTICLE_WEBPAGE_PURPOSE_PUBLIC,
    choices.ARTICLE_WEBPAGE_PURPOSE_CLASSIC,
)
PUBLIC_WEBPAGE_STATUSES = (
    choices.ARTICLE_WEBPAGE_STATUS_AVAILABLE,
    choices.ARTICLE_WEBPAGE_STATUS_VALID_CONTENT,
    choices.ARTICLE_WEBPAGE_STATUS_CONTENT_MISMATCH,
)


def _is_candidate(article):
    return bool(article and article.pk and getattr(article, "is_active", True))


def _is_published_migrated_article(article):
    if not article.sps_pkg_id or article.sps_pkg.origin != PKG_ORIGIN_MIGRATION:
        return False
    try:
        value = article.first_pubdate_iso
        published = (
            date.fromisoformat(value[:10]) if value else article.first_publication_date
        )
        return bool(published and published <= timezone.now().date())
    except (ValueError, TypeError):
        return False


def get_public_collections(article):
    """
    Coleções em que o artigo está público, com as mesmas evidências de
    is_public_article, separadas por coleção:

    - publicação concluída no site público da coleção por um pacote do
      Upload (evento "Package.publish on PUBLIC (acron)");
    - página pública ou do site clássico encontrada na coleção;
    - solicitação de mudança anterior, pública nas suas coleções;
    - artigo migrado já publicado, na coleção do artigo.

    Considera o Article de cada coleção (mesmo pid v3). A evidência
    anterior à separação por coleção (pacote publicado sem evento da
    coleção, solicitação sem coleções registradas, artigo migrado sem
    coleção) vale para todas as coleções do periódico.
    """
    if not _is_candidate(article):
        return []

    Article = apps.get_model("article", "Article")
    articles = [article]
    if article.pid_v3:
        articles = list(Article.objects.filter(pid_v3=article.pid_v3)) or articles

    journal_collections = list(
        Collection.objects.filter(journalcollection__journal_id=article.journal_id)
        .distinct()
        .order_by("acron")
    )
    acrons = set()
    in_all_collections = False

    # Upload: publicação concluída no site público
    name_to_acron = {
        get_publication_operation_name(collection_choices.PUBLIC, collection): (
            collection.acron
        )
        for collection in journal_collections
    }
    published_packages = apps.get_model("upload", "Package").objects.filter(
        article__in=articles, public_ws_status="published"
    )
    for package in published_packages:
        names = apps.get_model("upload", "UploadProcResult").objects.filter(
            proc=package,
            completed=True,
            name__startswith=get_publication_operation_name(collection_choices.PUBLIC),
        ).values_list("name", flat=True)
        found = {name_to_acron[name] for name in names if name in name_to_acron}
        if found:
            acrons.update(found)
        else:
            # publicado antes da separação por coleção
            in_all_collections = True

    # páginas encontradas nos sites
    acrons.update(
        apps.get_model("article", "ArticleWebPage")
        .objects.filter(
            article__in=articles,
            purpose__in=PUBLIC_WEBPAGE_PURPOSES,
            status__in=PUBLIC_WEBPAGE_STATUSES,
        )
        .values_list("collection__acron", flat=True)
    )

    # solicitações de mudança anteriores
    for request in apps.get_model("article", "RequestArticleChange").objects.filter(
        article__in=articles, was_public=True
    ):
        collections = list(request.public_collections.all())
        if collections:
            acrons.update(item.acron for item in collections)
        else:
            in_all_collections = True

    # artigo migrado já publicado
    for item in articles:
        if _is_published_migrated_article(item):
            if item.collection:
                acrons.add(item.collection.acron)
            else:
                in_all_collections = True

    return [
        collection
        for collection in journal_collections
        if in_all_collections or collection.acron in acrons
    ]


def is_public_article(article):
    """Require public evidence, never treating a QA-only publication as public."""
    if not _is_candidate(article):
        return False

    if article.package_set.filter(public_ws_status="published").exists():
        return True
    if article.pages.filter(
        purpose__in=PUBLIC_WEBPAGE_PURPOSES,
        status__in=PUBLIC_WEBPAGE_STATUSES,
    ).exists():
        return True
    if article.requestarticlechange_set.filter(was_public=True).exists():
        return True
    return _is_published_migrated_article(article)


def allowed_article_change_types(user, article):
    """Return authorized choice values, in declaration order, for this journal."""
    if (
        not user
        or not user.is_authenticated
        or not user.is_active
        or not is_public_article(article)
    ):
        return ()
    if user.is_superuser:
        return tuple(value for value, label in choices.REQUEST_CHANGE_TYPE)

    allowed = set()
    if user.has_perm("article.add_requestarticlechange"):
        collections = CollectionTeamMember.objects.filter(
            user=user,
            is_active_member=True,
            role__in=(TeamRole.MANAGER, TeamRole.MEMBER),
        ).values_list("collection_id", flat=True)
        if JournalCollection.objects.filter(
            journal_id=article.journal_id,
            collection_id__in=collections,
        ).exists():
            allowed.add(choices.RCT_UPDATE)

    if article.journal_id in get_user_permission_journal_ids(
        user, "article", "request_article_change"
    ):
        allowed.update(
            value
            for value, label in choices.REQUEST_CHANGE_TYPE
            if value != choices.RCT_UPDATE
        )
    return tuple(
        value for value, label in choices.REQUEST_CHANGE_TYPE if value in allowed
    )


def can_request_article_change(user, article, change_type=None):
    """With no type, report whether at least one change type is permitted."""
    allowed = allowed_article_change_types(user, article)
    return bool(allowed) if change_type is None else change_type in allowed
