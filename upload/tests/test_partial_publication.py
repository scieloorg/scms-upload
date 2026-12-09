"""
Publicação parcial: o pacote só é publicado no site (e a solicitação de
mudança só é concluída) quando todas as coleções despachadas confirmam a
publicação. A nova tentativa atinge somente as coleções que não
confirmaram.
"""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from article.models import Article, RequestArticleChange
from collection.models import Collection
from journal.models import Journal, JournalCollection
from upload import choices, flow_checks
from upload.models import Package, UploadProcResult, XMLError, XMLErrorReport
from upload.publication_results import (
    PUBLICATION_ATTEMPT_PREFIX,
    destination_result,
    record_publication_results,
)
from upload.tasks import task_upload_workflow_publish_article

pytestmark = pytest.mark.django_db

PUBLIC = "PUBLIC"


@pytest.fixture
def collections(admin_user):
    return {
        acron: Collection.objects.create(creator=admin_user, acron=acron)
        for acron in ("psi", "scl")
    }


@pytest.fixture
def package(admin_user, collections):
    journal = Journal.objects.create(creator=admin_user)
    for collection in collections.values():
        JournalCollection.create(admin_user, collection, journal)
    package = Package.objects.create(
        creator=admin_user,
        journal=journal,
        status=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
        qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
    )
    package.receive_collections(admin_user, list(collections.values()))
    return package


def _dispatch(package, retry=None, **collection_websites):
    return package.record_publication_dispatch(
        package.creator,
        collection_websites or {"psi": [PUBLIC], "scl": [PUBLIC]},
        retry=retry,
    )


def _confirm(package, collection):
    """Como Package.publish: registra a confirmação e avalia a conclusão"""
    event = UploadProcResult.create(
        package.creator,
        package,
        flow_checks.get_publication_operation_name(PUBLIC, collection),
    )
    event.finish(package.creator, completed=True, detail={})
    package.update_publication_stage(PUBLIC, True, collection=collection)
    package.refresh_from_db()


def _attempt(package, collection, published):
    attempt = UploadProcResult.create(
        package.creator, package, f"{PUBLICATION_ATTEMPT_PREFIX} {[PUBLIC]}"
    )
    response = {"completed": published, "error_category": "connection"}
    attempt.finish(
        package.creator,
        completed=published,
        detail={
            "websites": [PUBLIC],
            "collection_id": collection.id,
            "state": "published" if published else "failed",
            "publication": record_publication_results(
                [PUBLIC], [destination_result(PUBLIC, response, collection.acron)]
            ),
        },
    )


def test_update_is_completed_only_when_all_the_collections_confirm(
    package, collections
):
    article = Article.objects.create(creator=package.creator, journal=package.journal)
    change = RequestArticleChange.objects.create(
        creator=package.creator, article=article, was_public=True
    )
    change.packages.add(package)
    _dispatch(package)

    with patch.object(RequestArticleChange, "complete_if_published") as complete:
        _confirm(package, collections["psi"])

        assert package.status == choices.PACKAGE_STATUS_READY_TO_PUBLISH
        assert package.public_ws_status == choices.UNRELEASED
        complete.assert_not_called()

        _confirm(package, collections["scl"])

        assert package.status == choices.PACKAGE_STATUS_PUBLISHED
        assert package.public_ws_status == choices.PUBLISHED
        complete.assert_called_once()


def test_retry_reaches_only_the_collection_that_failed(package, collections):
    _dispatch(package)
    _confirm(package, collections["psi"])

    assert package.get_pending_collection_websites([PUBLIC]) == {
        "psi": [],
        "scl": [PUBLIC],
    }

    # a nova tentativa não inicia outro ciclo: psi continua confirmada
    _dispatch(package, retry=True, scl=[PUBLIC])
    assert package.get_pending_publication_collections(PUBLIC) == {"scl"}

    _confirm(package, collections["scl"])

    assert package.status == choices.PACKAGE_STATUS_PUBLISHED
    assert package.get_pending_publication_collections(PUBLIC) == set()


def test_new_publication_cycle_requires_all_the_collections_again(
    package, collections
):
    _dispatch(package)
    _confirm(package, collections["psi"])
    _dispatch(package)

    assert package.get_pending_publication_collections(PUBLIC) == {"psi", "scl"}


def test_publication_without_dispatch_keeps_the_previous_behavior(
    package, collections
):
    _confirm(package, collections["psi"])

    assert package.get_pending_publication_collections(PUBLIC) is None
    assert package.status == choices.PACKAGE_STATUS_PUBLISHED


def test_failure_of_a_collection_is_not_hidden_by_the_other(package, collections):
    _attempt(package, collections["scl"], published=False)
    _attempt(package, collections["psi"], published=True)

    situation = package.publication_situation(PUBLIC)

    assert situation["state"] == "failed"
    assert situation["attempt"].detail["collection_id"] == collections["scl"].id


def test_pending_review_is_separate_from_partial_publication(package, collections):
    report = XMLErrorReport.objects.create(
        creator=package.creator,
        package=package,
        creation=choices.REPORT_CREATION_DONE,
    )
    finding = XMLError.objects.create(creator=package.creator, report=report)
    _attempt(package, collections["scl"], published=False)
    _attempt(package, collections["psi"], published=True)

    assert package.work_status == choices.DOCUMENT_WORK_STATUS_WORKING

    report.save_responses(
        {finding.pk: choices.ER_REACTION_FIX}, package.creator, complete_review=True
    )

    assert package.work_status == choices.DOCUMENT_WORK_STATUS_WORKING
    assert package.can_finish_deposit
    assert package.finish_deposit(task_upload_workflow_publish_article=None)
    assert package.status == choices.PACKAGE_STATUS_READY_TO_PUBLISH
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE
    assert package.publication_situation(PUBLIC)["state"] == "failed"


def test_publication_is_published_when_the_last_attempt_of_each_collection_is(
    package, collections
):
    _attempt(package, collections["scl"], published=False)
    _attempt(package, collections["psi"], published=True)
    _attempt(package, collections["scl"], published=True)

    assert package.publication_situation(PUBLIC)["is_published"]


def test_dispatch_is_recorded_before_the_publication_of_each_collection():
    items = [
        SimpleNamespace(
            collection=SimpleNamespace(id=collection_id, acron=acron),
            collection_acron=acron,
            article=Mock(),
        )
        for collection_id, acron in ((1, "psi"), (2, "scl"))
    ]
    manager = Mock()
    manager.get_packages_in_collections.return_value = (items, [])
    with (
        patch("upload.tasks._get_user"),
        patch("upload.tasks.Package.objects.get", return_value=manager),
        patch("upload.tasks.ensure_journal_data_is_updated"),
        patch("upload.tasks.ensure_issue_data_is_updated"),
        patch("upload.tasks.UploadProcResult.create"),
        patch("upload.tasks.task_publish_article.delay") as delay,
    ):
        task_upload_workflow_publish_article.run(
            user_id=1,
            username="coordinator",
            websites=[PUBLIC],
            upload_package_id=1,
            collection_websites={"psi": [], "scl": [PUBLIC]},
            retry=True,
        )

    manager.record_publication_dispatch.assert_called_once()
    args, kwargs = manager.record_publication_dispatch.call_args
    assert args[1] == {"scl": [PUBLIC]}
    assert kwargs["retry"] is True
    assert [call.kwargs["collection_id"] for call in delay.call_args_list] == [2]
