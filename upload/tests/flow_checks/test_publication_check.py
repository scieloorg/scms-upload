"""
Verificações da publicação do pacote nos sites de cada coleção
(upload.flow_checks.publication_check).
"""

from types import SimpleNamespace

from upload import choices
from upload.flow_checks import publication_check
from upload.tests.flow_checks import package_double


def test_get_collection_websites():
    decided = {"scl": ["QA", "PUBLIC"], "psi": ["QA"]}
    assert publication_check.get_collection_websites(
        decided, "psi", ["QA", "PUBLIC"]
    ) == ["QA"]
    assert publication_check.get_collection_websites(decided, "arg", ["QA"]) == []
    # sem decisão por coleção
    assert publication_check.get_collection_websites(None, "arg", ["QA"]) == ["QA"]


def test_get_publication_operation_name():
    collection = SimpleNamespace(acron="scl")
    assert (
        publication_check.get_publication_operation_name("PUBLIC", collection)
        == "Package.publish on PUBLIC (scl)"
    )
    # publicação anterior à separação por coleção
    assert (
        publication_check.get_publication_operation_name("QA")
        == "Package.publish on QA"
    )


def test_publication_stage_checks():
    assert publication_check.keeps_public_approval_after_qa(
        package_double(
            qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
            status=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
            change_role=choices.CPR_ORIGINAL,
        )
    )
    assert not publication_check.keeps_public_approval_after_qa(
        package_double(
            qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
            status=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
        )
    )
    assert publication_check.updates_article_status_on_qa(package_double())
    assert not publication_check.updates_article_status_on_qa(
        package_double(change_role=choices.CPR_ORIGINAL)
    )
    assert publication_check.is_publication_completed({"result": "OK"})
    assert not publication_check.is_publication_completed({"result": "ERROR"})
    assert not publication_check.is_publication_completed(None)
