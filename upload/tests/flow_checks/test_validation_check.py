"""
Verificações da validação do pacote e da decisão sobre a sua publicação
(upload.flow_checks.validation_check).
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from upload import choices
from upload.flow_checks import validation_check
from upload.tests.flow_checks import package_double


def test_validation_results_and_blocking_errors():
    assert validation_check.has_validation_results(package_double())
    assert not validation_check.has_validation_results(package_double(numbers=None))
    assert validation_check.has_blocking_errors(package_double(blocking_errors=1))
    assert not validation_check.has_blocking_errors(package_double())


def test_publication_rules():
    assert validation_check.is_automatic_publication_rule(
        choices.FLEXIBLE_AUTO_PUBLICATION
    )
    assert validation_check.is_automatic_publication_rule(
        choices.STRICT_AUTO_PUBLICATION
    )
    assert not validation_check.is_automatic_publication_rule(
        choices.MANUAL_PUBLICATION
    )
    assert validation_check.is_strict_publication_rule(choices.STRICT_AUTO_PUBLICATION)
    assert not validation_check.is_strict_publication_rule(
        choices.FLEXIBLE_AUTO_PUBLICATION
    )


def test_requires_correction():
    assert validation_check.requires_correction(
        choices.PACKAGE_STATUS_PENDING_CORRECTION
    )
    assert not validation_check.requires_correction(
        choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS
    )
    assert not validation_check.requires_correction(
        choices.PACKAGE_STATUS_READY_TO_PREVIEW
    )


@pytest.mark.parametrize(
    "critical_errors, decision, expected",
    [
        (1, choices.PACKAGE_STATUS_PENDING_CORRECTION, True),
        (1, choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS, False),
        (0, choices.PACKAGE_STATUS_PENDING_CORRECTION, False),
    ],
)
def test_requires_correction_for_critical_errors(critical_errors, decision, expected):
    validator = SimpleNamespace(decision_for_critical_errors=decision)
    package = package_double(critical_errors=critical_errors)
    assert (
        validation_check.requires_correction_for_critical_errors(validator, package)
        is expected
    )


@pytest.mark.parametrize(
    "statuses, expected",
    [
        (
            [
                choices.PACKAGE_STATUS_PENDING_CORRECTION,
                choices.PACKAGE_STATUS_READY_TO_PREVIEW,
            ],
            choices.PACKAGE_STATUS_READY_TO_PREVIEW,
        ),
        (
            [
                choices.PACKAGE_STATUS_PENDING_CORRECTION,
                choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS,
            ],
            choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS,
        ),
        (
            [choices.PACKAGE_STATUS_PENDING_CORRECTION],
            choices.PACKAGE_STATUS_PENDING_CORRECTION,
        ),
        (
            [
                choices.PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION,
                choices.PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION,
            ],
            choices.PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION,
        ),
        ([], None),
    ],
)
def test_most_favorable_status(statuses, expected):
    assert validation_check.most_favorable_status(statuses) == expected


@pytest.mark.parametrize(
    "task, kwargs, expected",
    [
        (Mock(), {}, True),
        (None, {}, False),
        (Mock(), {"status": choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS}, True),
        (Mock(), {"status": choices.PACKAGE_STATUS_PUBLISHED}, False),
        (Mock(), {"is_validation_finished": False}, False),
        (Mock(), {"numbers": {}}, False),
        (Mock(), {"blocking_errors": 1}, False),
    ],
)
def test_is_ready_for_system_decision(task, kwargs, expected):
    package = package_double(**kwargs)
    assert validation_check.is_ready_for_system_decision(package, task) is expected


def test_qa_decisions():
    assert validation_check.is_decision_to_publish(
        choices.PACKAGE_STATUS_READY_TO_PREVIEW
    )
    assert validation_check.is_decision_to_publish(
        choices.PACKAGE_STATUS_READY_TO_PUBLISH
    )
    assert not validation_check.is_decision_to_publish(
        choices.PACKAGE_STATUS_PENDING_CORRECTION
    )
    assert validation_check.is_decision_to_depublish(choices.PACKAGE_STATUS_DEPUBLISHED)


def test_requires_joint_publication_decision():
    assert not validation_check.requires_joint_publication_decision(package_double())
    assert validation_check.requires_joint_publication_decision(
        package_double(requires_group_approval=True)
    )
    assert validation_check.requires_joint_publication_decision(
        package_double(linked=Mock(exists=Mock(return_value=True)))
    )
