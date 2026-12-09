"""
Coleções em que o artigo está público (get_public_collections): as mesmas
evidências de is_public_article, separadas por coleção. A solicitação de
mudança registra essas coleções quando é aberta.
"""

import pytest

from article import choices
from article.authorization import get_public_collections, is_public_article
from article.models import Article, ArticleWebPage, RequestArticleChange
from collection.models import Collection
from journal.models import Journal, JournalCollection
from upload.models import Package, UploadProcResult

pytestmark = pytest.mark.django_db


@pytest.fixture
def collections(admin_user):
    return {
        acron: Collection.objects.create(creator=admin_user, acron=acron)
        for acron in ("psi", "scl")
    }


@pytest.fixture
def article(admin_user, collections):
    journal = Journal.objects.create(creator=admin_user)
    for collection in collections.values():
        JournalCollection.create(admin_user, collection, journal)
    return Article.objects.create(creator=admin_user, journal=journal)


def _page(article, collection, purpose, status):
    return ArticleWebPage.objects.create(
        creator=article.creator,
        article=article,
        collection=collection,
        purpose=purpose,
        status=status,
    )


def _published_package(article, *names):
    package = Package.objects.create(
        creator=article.creator, article=article, public_ws_status="published"
    )
    for name in names:
        operation = UploadProcResult.create(article.creator, package, name)
        operation.finish(article.creator, completed=True, detail={})
    return package


def test_article_without_public_evidence(article):
    assert get_public_collections(article) == []
    assert not is_public_article(article)


@pytest.mark.parametrize(
    "purpose, status, public",
    [
        (
            choices.ARTICLE_WEBPAGE_PURPOSE_PUBLIC,
            choices.ARTICLE_WEBPAGE_STATUS_VALID_CONTENT,
            True,
        ),
        (
            choices.ARTICLE_WEBPAGE_PURPOSE_CLASSIC,
            choices.ARTICLE_WEBPAGE_STATUS_AVAILABLE,
            True,
        ),
        (
            choices.ARTICLE_WEBPAGE_PURPOSE_PUBLIC,
            choices.ARTICLE_WEBPAGE_STATUS_CONTENT_MISMATCH,
            True,
        ),
        (
            choices.ARTICLE_WEBPAGE_PURPOSE_PUBLIC,
            choices.ARTICLE_WEBPAGE_STATUS_NOT_CHECKED,
            False,
        ),
        # a publicação no QA não torna o artigo público
        (
            choices.ARTICLE_WEBPAGE_PURPOSE_QA,
            choices.ARTICLE_WEBPAGE_STATUS_VALID_CONTENT,
            False,
        ),
    ],
)
def test_page_found_on_the_website_of_the_collection(
    article, collections, purpose, status, public
):
    _page(article, collections["scl"], purpose, status)

    assert get_public_collections(article) == (
        [collections["scl"]] if public else []
    )
    assert is_public_article(article) is public


def test_upload_publication_in_the_collection(article, collections):
    _published_package(article, "Package.publish on PUBLIC (psi)")

    assert get_public_collections(article) == [collections["psi"]]


def test_upload_publication_before_the_collections_is_public_in_all(
    article, collections
):
    _published_package(article, "Package.publish on PUBLIC")

    assert get_public_collections(article) == [collections["psi"], collections["scl"]]


def test_previous_change_request_keeps_its_collections(article, collections):
    previous = RequestArticleChange.objects.create(
        creator=article.creator,
        article=article,
        change_type=choices.RCT_UPDATE,
        status=choices.RCS_COMPLETED,
        was_public=True,
    )
    previous.public_collections.set([collections["scl"]])

    assert get_public_collections(article) == [collections["scl"]]

    # solicitação anterior à separação por coleção: todas
    previous.public_collections.clear()
    assert get_public_collections(article) == [collections["psi"], collections["scl"]]


def test_change_request_records_the_collections_where_the_article_is_public(
    admin_user, article, collections
):
    _page(
        article,
        collections["scl"],
        choices.ARTICLE_WEBPAGE_PURPOSE_PUBLIC,
        choices.ARTICLE_WEBPAGE_STATUS_VALID_CONTENT,
    )

    change = RequestArticleChange.request(
        admin_user, article, choices.RCT_UPDATE, "corrige a afiliação"
    )

    assert change.was_public
    assert list(change.public_collections.all()) == [collections["scl"]]
