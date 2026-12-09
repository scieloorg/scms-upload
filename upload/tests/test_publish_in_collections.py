"""
task_upload_workflow_publish_article publica o pacote em cada coleção, nos
sites decididos para ela, com o Article da coleção (PackageInCollection).
"""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from upload.tasks import task_upload_workflow_publish_article


def _item(acron, collection_id, article=True):
    return SimpleNamespace(
        collection=SimpleNamespace(id=collection_id, acron=acron),
        collection_acron=acron,
        article=Mock() if article else None,
    )


def _run(items, errors=(), websites=("QA", "PUBLIC"), collection_websites=None):
    manager = Mock()
    manager.get_packages_in_collections.return_value = (items, list(errors))
    event = Mock()
    with (
        patch("upload.tasks._get_user"),
        patch("upload.tasks.Package.objects.get", return_value=manager),
        patch("upload.tasks.ensure_journal_data_is_updated"),
        patch("upload.tasks.ensure_issue_data_is_updated"),
        patch("upload.tasks.UploadProcResult.create", return_value=event) as create,
        patch("upload.tasks.task_publish_article.delay") as delay,
    ):
        task_upload_workflow_publish_article.run(
            user_id=1,
            username="coordinator",
            websites=list(websites),
            upload_package_id=1,
            collection_websites=collection_websites,
        )
    published = {
        call.kwargs["collection_id"]: call.args[2] for call in delay.call_args_list
    }
    return published, create, event


def test_publishes_each_collection_on_its_websites():
    psi, scl = _item("psi", 1), _item("scl", 2)

    published, create, event = _run(
        [psi, scl], collection_websites={"psi": ["QA"], "scl": ["QA", "PUBLIC"]}
    )

    assert published == {1: ["QA"], 2: ["QA", "PUBLIC"]}
    psi.article.create_or_update_article_collections.assert_called_once()
    scl.article.create_or_update_article_collections.assert_called_once()
    create.assert_not_called()


def test_collection_without_decided_websites_is_not_published():
    published, *_ = _run(
        [_item("psi", 1), _item("scl", 2)], collection_websites={"scl": ["QA"]}
    )

    assert published == {2: ["QA"]}


def test_without_decision_by_collection_all_collections_receive_the_websites():
    # ex.: nova tentativa de publicação
    published, *_ = _run([_item("psi", 1), _item("scl", 2)], websites=["PUBLIC"])

    assert published == {1: ["PUBLIC"], 2: ["PUBLIC"]}


def test_impediment_of_a_collection_does_not_block_the_others():
    published, create, event = _run(
        [_item("psi", 1, article=False), _item("scl", 2)],
        errors=[ValueError("mex has no PID")],
        websites=["QA"],
    )

    assert published == {2: ["QA"]}
    assert create.call_args.args[2] == "Publication blocked in collections"
    detail = event.finish.call_args.kwargs["detail"]
    assert detail["collections"] == ["scl"]
    assert detail["errors"] == ["mex has no PID", "Article was not created for psi"]
