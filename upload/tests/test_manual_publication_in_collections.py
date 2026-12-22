"""
A aprovação manual (decisão "pronto para publicar") respeita as regras de
cada coleção do pacote: o pacote é publicado no site público somente nas
coleções cujas regras o aceitam. Um artigo já publicado em uma coleção
sempre pode ser atualizado nela, ainda que o pacote tenha defeitos.
"""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import pytest
from django.utils.translation import override

from article import choices as article_choices
from article.models import Article, RequestArticleChange
from collection.models import Collection
from package.models import SPSPkg
from upload import choices, flow_checks
from upload.models import (
    CollectionsUploadValidator,
    Package,
    UploadValidator,
    XMLError,
    XMLErrorReport,
)
from upload.publication_results import PUBLICATION_FAILED

pytestmark = pytest.mark.django_db


@pytest.fixture
def collections(admin_user):
    return {
        acron: Collection.objects.create(creator=admin_user, acron=acron)
        for acron in ("psi", "scl")
    }


@pytest.fixture
def package(admin_user):
    """Pacote validado com erros toleráveis (10% de erros no XML)"""
    sps_pkg = SPSPkg.objects.create(
        creator=admin_user,
        registered_in_core=True,
        valid_texts=True,
        valid_components=True,
    )
    article = Article.objects.create(creator=admin_user, sps_pkg=sps_pkg)
    return Package.objects.create(
        creator=admin_user,
        article=article,
        sps_pkg=sps_pkg,
        status=choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS,
        qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
        numbers={"total_validations": 10, "total_xml_issues": 1},
        xml_errors_percentage=Decimal("10"),
        xml_warnings_percentage=Decimal("0"),
    )


def _rules(collections, **publication_rules):
    return CollectionsUploadValidator(
        [
            UploadValidator(collection=collections[acron], publication_rule=rule)
            for acron, rule in sorted(publication_rules.items())
        ]
    )


def _prepared(package, collections):
    """Retorno de Package.prepare_sps_package: pacote preparado nas coleções"""
    items = [
        SimpleNamespace(
            collection=collection,
            collection_acron=acron,
            is_linked_to_collection=True,
            article=package.article,
            sps_pkg=package.sps_pkg,
        )
        for acron, collection in sorted(collections.items())
    ]
    return items, []


def _process_qa_decision(package, collections, rules, task, reason=None):
    with (
        patch.object(
            Package, "upload_validator", new_callable=PropertyMock,
            return_value=rules,
        ),
        patch.object(
            Package,
            "get_collections",
            return_value=[collections["psi"], collections["scl"]],
        ),
        patch.object(Package, "xml_with_pre", new_callable=PropertyMock),
        patch.object(Package, "check_xml_changed", return_value=False),
        patch.object(
            Package,
            "prepare_sps_package",
            return_value=_prepared(package, collections),
        ),
    ):
        return package.process_qa_decision(
            package.creator, task, critical_approval_reason=reason
        )


def test_manual_approval_publishes_only_in_collections_whose_rules_accept_it(
    package, collections
):
    # psi (estrita) exige a correção dos erros; scl (flexível) os tolera
    rules = _rules(
        collections,
        psi=choices.STRICT_AUTO_PUBLICATION,
        scl=choices.FLEXIBLE_AUTO_PUBLICATION,
    )
    task = Mock()

    assert _process_qa_decision(package, collections, rules, task)

    kwargs = task.apply_async.call_args.kwargs["kwargs"]
    assert kwargs["websites"] == ["PUBLIC"]
    assert kwargs["collection_websites"] == {"psi": [], "scl": ["PUBLIC"]}
    operation = package.upload_proc_result.get(name="process_qa_decision")
    assert operation.completed
    assert operation.detail["public_collections"] == ["scl"]


def test_collection_with_manual_rule_accepts_the_manual_approval(
    package, collections
):
    rules = _rules(
        collections,
        psi=choices.MANUAL_PUBLICATION,
        scl=choices.STRICT_AUTO_PUBLICATION,
    )
    task = Mock()

    assert _process_qa_decision(package, collections, rules, task)

    kwargs = task.apply_async.call_args.kwargs["kwargs"]
    assert kwargs["collection_websites"] == {"psi": ["PUBLIC"], "scl": []}


def test_manual_approval_is_refused_when_no_collection_rule_accepts_it(
    package, collections
):
    rules = _rules(
        collections,
        psi=choices.STRICT_AUTO_PUBLICATION,
        scl=choices.STRICT_AUTO_PUBLICATION,
    )
    task = Mock()

    assert not _process_qa_decision(package, collections, rules, task)

    task.apply_async.assert_not_called()
    operation = package.upload_proc_result.get(name="process_qa_decision")
    assert not operation.completed
    assert operation.detail["public_collections"] == []
    assert operation.detail["collection_decisions"]["psi"]["manual_publication"] is False


def test_critical_approval_requires_justification(package, collections):
    package.critical_errors = 1
    package.save()
    rules = _rules(collections, scl=choices.MANUAL_PUBLICATION)
    task = Mock()

    assert not _process_qa_decision(package, collections, rules, task, reason="false_positive")
    task.apply_async.assert_not_called()


def test_exceptional_approval_requires_a_public_destination(
    package, collections
):
    package.critical_errors = 1
    package.xml_review_closed_for_resubmission = True
    package.save()
    rules = _rules(
        collections,
        psi=choices.STRICT_AUTO_PUBLICATION,
        scl=choices.MANUAL_PUBLICATION,
    )
    for validator in rules.validators:
        validator.decision_for_critical_errors = choices.PACKAGE_STATUS_PENDING_CORRECTION
    task = Mock()

    package.qa_comment = "Approved after editorial review"
    package.save(update_fields=["qa_comment"])
    package.sps_pkg.registered_in_core = False
    assert not _process_qa_decision(package, collections, rules, task, reason="false_positive")
    task.apply_async.assert_not_called()
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE

    package.sps_pkg.registered_in_core = True
    with override("en"):
        assert not _process_qa_decision(package, collections, rules, task, reason=None)
    refusal = package.upload_proc_result.filter(name="process_qa_decision").latest("pk")
    assert "Choose the reason for the exceptional approval." in refusal.detail["exception_message"]
    task.apply_async.assert_not_called()

    assert _process_qa_decision(package, collections, rules, task, reason="false_positive")
    assert task.apply_async.call_args.kwargs["kwargs"]["collection_websites"] == {
        "psi": ["PUBLIC"],
        "scl": ["PUBLIC"],
    }
    event = package.upload_proc_result.get(completed=True, name="process_qa_decision")
    assert event.detail["comment"] == package.qa_comment
    assert event.detail["critical_approval_reason"] == "false_positive"
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_NO_PENDING_WORK
    assert package.public_ws_status != choices.PUBLISHED
    assert package.critical_errors == 1
    assert package.xml_review_is_closed


@pytest.fixture
def blocked_package(package):
    report = XMLErrorReport.objects.create(package=package, creator=package.creator)
    XMLError.objects.create(
        report=report,
        creator=package.creator,
        status=choices.VALIDATION_RESULT_BLOCKING,
        data={"expected_value_source": "catalog"},
    )
    report.finish_validations()
    package.calculate_validation_numbers()
    package.qa_comment = "Exceptional approval"
    package.save()
    return package


@pytest.mark.parametrize("critical_errors", [0, 1])
def test_xml_blocker_requires_exceptional_approval(blocked_package, collections, critical_errors):
    package = blocked_package
    package.critical_errors = critical_errors
    package.save(update_fields=["critical_errors"])
    rules = _rules(collections, scl=choices.STRICT_AUTO_PUBLICATION)
    task = Mock()

    assert not _process_qa_decision(package, collections, rules, task)
    task.apply_async.assert_not_called()

    assert _process_qa_decision(package, collections, rules, task, reason="false_positive")
    assert task.apply_async.call_args.kwargs["kwargs"]["collection_websites"]["scl"] == ["PUBLIC"]


@pytest.fixture
def approved_package(blocked_package, collections):
    rules = _rules(collections, scl=choices.STRICT_AUTO_PUBLICATION)
    assert _process_qa_decision(blocked_package, collections, rules, Mock(), reason="false_positive")

    with patch.object(Package, "upload_validator", new_callable=PropertyMock, return_value=rules):
        yield blocked_package


def test_exceptional_approval_allows_production_retry(approved_package):
    situation = {"state": PUBLICATION_FAILED}
    retry = flow_checks.get_publication_retry(
        approved_package, situations={flow_checks.PUBLIC: situation}
    )

    assert retry == (flow_checks.PUBLIC, situation)


def test_exceptional_publication_is_limited_to_approved_destinations(approved_package, collections):
    package = approved_package
    publish = Mock(return_value={"result": "OK"})

    with patch.object(Package, "in_collection", return_value=package):
        package.publish(package.creator, publish, flow_checks.QA, {}, collection=collections["scl"])
        package.publish(package.creator, publish, flow_checks.PUBLIC, {}, collection=collections["psi"])
        publish.assert_not_called()

        response = package.publish(
            package.creator, publish, flow_checks.PUBLIC, {}, collection=collections["scl"]
        )

    assert response["completed"]
    publish.assert_called_once()
    assert package.blocking_errors == 1


def test_ordinary_findings_can_receive_explicit_exceptional_approval(package, collections):
    package.qa_comment = "Exceptional approval"
    package.save(update_fields=["qa_comment"])
    rules = _rules(collections, scl=choices.STRICT_AUTO_PUBLICATION)
    task = Mock()

    assert _process_qa_decision(package, collections, rules, task, reason="false_positive")
    assert task.apply_async.call_args.kwargs["kwargs"]["collection_websites"]["scl"] == ["PUBLIC"]


def test_correction_invalidates_previous_critical_approval(package, collections):
    package.critical_errors = 1
    package.qa_comment = "Exceptional approval"
    package.save()
    rules = _rules(collections, scl=choices.MANUAL_PUBLICATION)
    assert _process_qa_decision(package, collections, rules, Mock(), reason="false_positive")

    package.qa_decision = choices.PACKAGE_STATUS_PENDING_CORRECTION
    package.save()
    assert _process_qa_decision(package, collections, rules, Mock())

    package.qa_decision = choices.PACKAGE_STATUS_READY_TO_PUBLISH
    package.save()
    package.sps_pkg.registered_in_core = False
    assert not _process_qa_decision(package, collections, rules, Mock())
    assert package.upload_proc_result.filter(
        name="process_qa_decision", completed=True,
        detail__decision=choices.PACKAGE_STATUS_PENDING_CORRECTION,
    ).exists()
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE
    assert package.get_collections_with_current_exceptional_approval() is None


def test_exceptional_retry_stays_in_approved_collections_after_dispatch(package, collections):
    package.critical_errors = 1
    package.qa_comment = "Exceptional approval"
    package.save()
    rules = _rules(collections, scl=choices.MANUAL_PUBLICATION)
    assert _process_qa_decision(package, collections, rules, Mock(), reason="false_positive")
    package.record_publication_dispatch(package.creator, {"scl": ["PUBLIC"]})

    with (
        patch.object(Package, "get_collections", return_value=[collections["scl"]]),
        patch.object(Package, "upload_validator", new_callable=PropertyMock) as validator,
    ):
        validator.return_value = rules
        assert package.get_pending_collection_websites(["PUBLIC"]) == {"scl": ["PUBLIC"]}
        validator.return_value = _strict_rules(collections)
        assert package.get_pending_collection_websites(["PUBLIC"]) == {"scl": ["PUBLIC"]}
        validator.return_value = _rules(collections, psi=choices.STRICT_AUTO_PUBLICATION)
        assert package.get_pending_collection_websites(["PUBLIC"]) == {"scl": []}


def test_publication_retry_respects_the_rules_of_each_collection(
    package, collections
):
    rules = _rules(
        collections,
        psi=choices.STRICT_AUTO_PUBLICATION,
        scl=choices.FLEXIBLE_AUTO_PUBLICATION,
    )
    with (
        patch.object(
            Package, "upload_validator", new_callable=PropertyMock,
            return_value=rules,
        ),
        patch.object(
            Package,
            "get_collections",
            return_value=[collections["psi"], collections["scl"]],
        ),
    ):
        assert package.get_collection_websites(["PUBLIC"]) == {
            "psi": [],
            "scl": ["PUBLIC"],
        }
        # o QA não depende das regras das coleções
        assert package.get_collection_websites(["QA"]) == {
            "psi": ["QA"],
            "scl": ["QA"],
        }


def _strict_rules(collections):
    """psi e scl exigem a correção dos erros do pacote"""
    return _rules(
        collections,
        psi=choices.STRICT_AUTO_PUBLICATION,
        scl=choices.STRICT_AUTO_PUBLICATION,
    )


def _change_request(package, *collections, was_public=True):
    """Solicitação de mudança do pacote: o artigo era público nas coleções"""
    change = RequestArticleChange.objects.create(
        creator=package.creator,
        article=package.article,
        change_type=article_choices.RCT_UPDATE,
        status=article_choices.RCS_RECEIVED,
        was_public=was_public,
    )
    change.public_collections.set(collections)
    package.change_requests.add(change)
    return change


def test_published_article_is_updated_even_if_the_rules_do_not_accept_the_package(
    package, collections
):
    _change_request(package, collections["psi"])
    task = Mock()

    assert _process_qa_decision(package, collections, _strict_rules(collections), task)

    kwargs = task.apply_async.call_args.kwargs["kwargs"]
    assert kwargs["collection_websites"] == {"psi": ["PUBLIC"], "scl": []}
    operation = package.upload_proc_result.get(name="process_qa_decision")
    assert operation.completed
    assert operation.detail["published_collections"] == ["psi"]


def test_request_without_collections_updates_the_article_in_all_of_them(
    package, collections
):
    """Solicitação anterior à separação por coleção"""
    _change_request(package)
    task = Mock()

    assert _process_qa_decision(package, collections, _strict_rules(collections), task)

    kwargs = task.apply_async.call_args.kwargs["kwargs"]
    assert kwargs["collection_websites"] == {"psi": ["PUBLIC"], "scl": ["PUBLIC"]}


def test_without_change_request_the_article_is_not_published(package, collections):
    task = Mock()

    assert package.get_published_collections() == []
    assert not _process_qa_decision(
        package, collections, _strict_rules(collections), task
    )
    task.apply_async.assert_not_called()


def test_issue_republication_updates_the_collections_where_it_is_published(
    package, collections
):
    """Pacote publicado automaticamente: sem aprovação manual"""
    package.qa_decision = None
    package.save()
    _change_request(package, collections["scl"])
    with (
        patch.object(
            Package, "upload_validator", new_callable=PropertyMock,
            return_value=_strict_rules(collections),
        ),
        patch.object(
            Package,
            "get_collections",
            return_value=[collections["psi"], collections["scl"]],
        ),
    ):
        assert package.get_collection_websites(["PUBLIC"]) == {
            "psi": [],
            "scl": ["PUBLIC"],
        }
