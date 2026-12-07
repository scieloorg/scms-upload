from unittest.mock import Mock, PropertyMock, patch

import pytest

from article.models import Article
from package.models import SPSPkg
from upload import choices
from upload.models import Package, UploadValidator, ValidationReport, XMLError, XMLErrorReport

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
        status=choices.PS_ENQUEUED_FOR_VALIDATION,
    )


@pytest.mark.parametrize(
    "policy, critical_decision, result, xml_warning, warning_limit, expected",
    [
        ("flexible", "pending-correction", "CRITICAL", False, 50, False),
        ("flexible", "validated-with-errors", "CRITICAL", True, 50, True),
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
    validated_package, finding, finished, expected_status, websites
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
        publication_rule=choices.STRICT_AUTO_PUBLICATION,
        decision_for_critical_errors=choices.PS_PENDING_CORRECTION,
    )
    with (
        patch.object(
            Package,
            "upload_validator",
            new_callable=PropertyMock,
            return_value=validator,
        ),
        patch.object(Package, "xml_with_pre", new_callable=PropertyMock),
        patch.object(Package, "check_xml_changed", return_value=False),
        patch.object(Package, "prepare_sps_package") as prepare,
    ):
        package.finish_reception(task)

    assert package.status == expected_status
    if not websites:
        prepare.assert_not_called()
        task.apply_async.assert_not_called()
    else:
        assert task.apply_async.call_args.kwargs["kwargs"]["websites"] == websites

    if websites == ["QA"]:
        package.update_publication_stage("QA", completed=True)
        package.refresh_from_db()
        assert package.qa_ws_status == choices.PUBLISHED
        assert package.status == expected_status


@pytest.mark.parametrize("counter", ["total_blocking", "blocking_errors", "field"])
def test_persisted_validation_blockers_prevent_both_destinations(
    validated_package, counter
):
    package = validated_package
    package.status = choices.PS_PENDING_CORRECTION
    package.numbers = {"total_validations": 1}
    if counter == "field":
        package.blocking_errors = 1
    else:
        package.numbers[counter] = 1

    validator = UploadValidator(publication_rule=choices.FLEXIBLE_AUTO_PUBLICATION)
    with patch.object(Package, "prepare_to_publish") as prepare:
        package.process_system_decision(Mock())

    prepare.assert_not_called()
    assert not validator.can_publish_automatically(package)


@pytest.mark.parametrize(
    "decision, policy, websites",
    [
        ("ready-to-preview", "flexible", ["QA"]),
        ("ready-to-publish", "manual", ["PUBLIC"]),
    ],
)
def test_manual_action_uses_the_selected_destination(
    validated_package, decision, policy, websites
):
    package = validated_package
    package.qa_decision = decision
    package.numbers = {"total_validations": 1}
    package.save()

    task = Mock()
    validator = UploadValidator(publication_rule=policy)
    with (
        patch.object(
            Package,
            "upload_validator",
            new_callable=PropertyMock,
            return_value=validator,
        ),
        patch.object(Package, "xml_with_pre", new_callable=PropertyMock),
        patch.object(Package, "check_xml_changed", return_value=False),
        patch.object(Package, "prepare_sps_package"),
    ):
        assert package.process_qa_decision(package.creator, task)

    assert task.apply_async.call_args.kwargs["kwargs"]["websites"] == websites
    operation = package.upload_proc_result.get(name="process_qa_decision")
    assert operation.completed
    assert operation.detail["decision"] == decision
