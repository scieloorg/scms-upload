from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import pytest

from article.models import Article
from collection.models import Collection
from package.models import SPSPkg
from upload import choices
from upload.models import (
    CollectionsUploadValidator,
    Package,
    UploadValidator,
    ValidationReport,
    XMLError,
    XMLErrorReport,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def validated_package(admin_user):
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
        status=choices.PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION,
    )


@pytest.fixture
def collection(admin_user):
    return Collection.objects.create(creator=admin_user, acron="scl")


def prepared_in(package, collection):
    """Retorno de Package.prepare_sps_package: pacote preparado na coleção"""
    item = SimpleNamespace(
        collection=collection,
        collection_acron=collection.acron,
        is_linked_to_collection=True,
        article=package.article,
        sps_pkg=package.sps_pkg,
    )
    return [item], []


@pytest.mark.parametrize(
    "policy, critical_decision, result, xml_warning, warning_limit, expected",
    [
        ("flexible", "pending-correction", "CRITICAL", False, 50, False),
        ("flexible", "validated-with-errors", "CRITICAL", True, 50, False),
        ("flexible", "validated-with-errors", "OK", True, 49, False),
        ("strict", "pending-correction", "INFO", False, 50, True),
        ("strict", "validated-with-errors", "WARNING", False, 50, False),
        ("strict", "validated-with-errors", "OK", True, 50, False),
        ("manual", "validated-with-errors", "OK", False, 50, False),
    ],
)
def test_public_automatic_policy(
    validated_package, policy, critical_decision, result, xml_warning, warning_limit, expected
):
    package = validated_package
    report = ValidationReport.objects.create(
        package=package,
        creator=package.creator,
        category=choices.VAL_CAT_PACKAGE_FILE,
    )
    report.add_validation_result(status=result, message="Package check")
    report.finish_validations()
    if xml_warning:
        xml_report = XMLErrorReport.objects.create(
            package=package,
            creator=package.creator,
            category=choices.VAL_CAT_XML_CONTENT,
        )
        XMLError.objects.create(
            report=xml_report,
            creator=package.creator,
            status=choices.VALIDATION_RESULT_WARNING,
        )
        xml_report.finish_validations()
    package.calculate_validation_numbers()

    validator = UploadValidator(
        publication_rule=policy,
        decision_for_critical_errors=critical_decision,
        max_xml_warnings_percentage=warning_limit,
    )

    assert validator.can_publish_automatically(package) is expected


@pytest.mark.parametrize(
    "finding, finished, expected_status, websites",
    [
        ("CRITICAL", True, "pending-correction", ["QA"]),
        ("BLOCKING", True, "pending-correction", []),
        ("OK", False, "enqueued-for-validation", []),
        ("OK", True, "ready-to-publish", ["QA", "PUBLIC"]),
    ],
)
def test_reception_routes_by_destination(
    validated_package, collection, finding, finished, expected_status, websites
):
    package = validated_package
    report = ValidationReport.objects.create(
        package=package,
        creator=package.creator,
        category=choices.VAL_CAT_PACKAGE_FILE,
        creation=choices.REPORT_CREATION_WIP,
    )
    report.add_validation_result(status=finding, message="Package check")
    if finished:
        report.finish_validations()

    task = Mock()
    validator = UploadValidator(
        collection=collection,
        publication_rule=choices.STRICT_AUTO_PUBLICATION,
        decision_for_critical_errors=choices.PACKAGE_STATUS_PENDING_CORRECTION,
    )
    with (
        patch.object(
            Package,
            "upload_validator",
            new_callable=PropertyMock,
            return_value=CollectionsUploadValidator([validator]),
        ),
        patch.object(Package, "xml_with_pre", new_callable=PropertyMock),
        patch.object(Package, "check_xml_changed", return_value=False),
        patch.object(
            Package,
            "prepare_sps_package",
            return_value=prepared_in(package, collection),
        ) as prepare,
    ):
        package.finish_reception(task)

    assert package.status == expected_status
    if finding == "BLOCKING":
        assert package.blocking_errors == 1
        assert not validator.can_publish_automatically(package)

    if not websites:
        prepare.assert_not_called()
        task.apply_async.assert_not_called()
    else:
        kwargs = task.apply_async.call_args.kwargs["kwargs"]
        assert kwargs["websites"] == websites
        assert kwargs["collection_websites"] == {"scl": websites}

    if websites == ["QA"]:
        package.update_publication_stage("QA", completed=True)
        package.refresh_from_db()
        assert package.qa_ws_status == choices.PUBLISHED
        assert package.status == expected_status


@pytest.mark.parametrize(
    "decision, policy, websites",
    [
        ("ready-to-preview", "flexible", ["QA"]),
        ("ready-to-publish", "manual", ["PUBLIC"]),
    ],
)
def test_manual_action_uses_the_selected_destination(
    validated_package, collection, decision, policy, websites
):
    package = validated_package
    package.qa_decision = decision
    package.numbers = {"total_validations": 1}
    package.save()

    task = Mock()
    validator = UploadValidator(collection=collection, publication_rule=policy)
    with (
        patch.object(
            Package,
            "upload_validator",
            new_callable=PropertyMock,
            return_value=CollectionsUploadValidator([validator]),
        ),
        patch.object(Package, "xml_with_pre", new_callable=PropertyMock),
        patch.object(Package, "check_xml_changed", return_value=False),
        patch.object(
            Package,
            "prepare_sps_package",
            return_value=prepared_in(package, collection),
        ),
    ):
        assert package.process_qa_decision(package.creator, task)

    assert task.apply_async.call_args.kwargs["kwargs"]["websites"] == websites
    operation = package.upload_proc_result.get(name="process_qa_decision")
    assert operation.completed
    assert operation.detail["decision"] == decision


@pytest.mark.parametrize("exceptional", [False, True], ids=["ordinary", "exceptional"])
def test_reciprocally_linked_packages_wait_for_both_publication_decisions(
    validated_package, collection, exceptional
):
    first = validated_package
    first.numbers = {"total_validations": 1}
    reason = None
    if exceptional:
        first.critical_errors = 1
        first.qa_comment = "Publicação excepcional aprovada pelo analista."
        reason = "correction_pending"
    first.save()
    second = Package.objects.create(
        creator=first.creator, article=first.article, sps_pkg=first.sps_pkg,
        numbers={"total_validations": 1},
    )
    first.linked.add(second)
    second.linked.add(first)
    task = Mock()
    rules = CollectionsUploadValidator(
        [
            UploadValidator(
                collection=collection,
                publication_rule=choices.FLEXIBLE_AUTO_PUBLICATION,
            )
        ]
    )

    with (
        patch.object(
            Package, "upload_validator", new_callable=PropertyMock,
            return_value=rules,
        ),
        patch.object(Package, "get_collections", return_value=[collection]),
        patch.object(Package, "xml_with_pre", new_callable=PropertyMock),
        patch.object(Package, "check_xml_changed", return_value=False),
        patch.object(
            Package,
            "prepare_sps_package",
            return_value=prepared_in(first, collection),
        ),
    ):
        first.qa_decision = choices.PACKAGE_STATUS_READY_TO_PUBLISH
        first.save()
        assert first.process_qa_decision(first.creator, task, critical_approval_reason=reason)
        task.apply_async.assert_not_called()
        decision = first.upload_proc_result.get(name="process_qa_decision")
        assert decision.completed
        assert decision.detail["waiting_for_related_packages"]
        if exceptional:
            assert decision.detail["exceptional_publication_approved"]
            assert decision.detail["critical_approval_reason"] == reason

        first.update_publication_stage("QA", completed=True)

        assert not second.can_publish_automatically
        second.qa_decision = choices.PACKAGE_STATUS_READY_TO_PUBLISH
        second.save()
        assert second.process_qa_decision(second.creator, task)

    deliveries = [
        (call.kwargs["kwargs"]["upload_package_id"], call.kwargs["kwargs"]["websites"])
        for call in task.apply_async.call_args_list
    ]
    assert deliveries == [(second.pk, ["PUBLIC"]), (first.pk, ["PUBLIC"])]
    # o pacote vinculado é publicado conforme as regras das suas coleções
    member = task.apply_async.call_args_list[1].kwargs["kwargs"]
    assert member["collection_websites"] == {"scl": ["PUBLIC"]}
