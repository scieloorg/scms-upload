"""
Verificações da recepção do pacote (upload.flow_checks.reception_check).
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from upload import choices
from upload.flow_checks import reception_check
from upload.tests.flow_checks import package_double


def _user(**kwargs):
    data = dict(is_authenticated=True, is_active=True, is_superuser=False)
    data.update(kwargs)
    return SimpleNamespace(**data)


JOURNAL = SimpleNamespace(id=1)


@pytest.mark.parametrize(
    "user, journal, membership, expected",
    [
        (None, JOURNAL, {"journal_list_ids": [1]}, False),
        (_user(is_authenticated=False), JOURNAL, {"journal_list_ids": [1]}, False),
        (_user(is_active=False), JOURNAL, {"journal_list_ids": [1]}, False),
        (_user(is_superuser=True), None, {}, True),
        (_user(), JOURNAL, {"journal_list_ids": [1]}, True),
        (_user(), JOURNAL, {"journal_list_ids": [2]}, False),
        (_user(), None, {"journal_list_ids": [1]}, False),
    ],
)
def test_is_authorized_to_submit_for_journal(user, journal, membership, expected):
    assert (
        reception_check.is_authorized_to_submit_for_journal(user, journal, membership)
        is expected
    )


@pytest.mark.parametrize(
    "user, membership, expected",
    [
        (None, {}, False),
        (_user(is_active=False), {"journal_list_ids": [1]}, False),
        (_user(is_superuser=True), {}, True),
        (_user(), {"journal_list_ids": [1]}, True),
        (_user(), {"journal_list_ids": [2]}, False),
    ],
)
def test_is_authorized_for_registered_article(user, membership, expected):
    article = SimpleNamespace(journal_id=1)
    assert (
        reception_check.is_authorized_for_registered_article(user, article, membership)
        is expected
    )


def test_is_waiting_for_reception():
    assert reception_check.is_waiting_for_reception(
        package_double(status=choices.PACKAGE_STATUS_SUBMITTED)
    )
    assert not reception_check.is_waiting_for_reception(
        package_double(status=choices.PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION)
    )


@pytest.mark.parametrize(
    "name, exists, expected",
    [
        ("pkg.zip", True, True),
        ("pkg.zip", False, False),
        ("", True, False),
    ],
)
def test_has_submitted_file(name, exists, expected):
    file = MagicMock()
    file.__bool__.return_value = bool(name)
    file.name = name
    file.storage.exists.return_value = exists
    assert reception_check.has_submitted_file(package_double(file=file)) is expected


def test_is_reception_accepted():
    assert reception_check.is_reception_accepted({})
    assert reception_check.is_reception_accepted(
        {"error_level": choices.VALIDATION_RESULT_FAILURE}
    )
    assert not reception_check.is_reception_accepted(
        {"error_level": choices.VALIDATION_RESULT_BLOCKING}
    )


def test_has_collections_to_receive():
    assert reception_check.has_collections_to_receive([SimpleNamespace(acron="scl")])
    assert not reception_check.has_collections_to_receive([])


@pytest.mark.parametrize(
    "response, journal, issue, expected",
    [
        ({}, "journal", "issue", False),
        ({"error_message": "error"}, "journal", "issue", True),
        ({}, None, "issue", True),
        ({}, "journal", None, True),
    ],
)
def test_is_reception_blocked(response, journal, issue, expected):
    package = package_double(journal=journal, issue=issue)
    assert reception_check.is_reception_blocked(response, package) is expected


def test_requires_registered_pid_in_xml():
    assert reception_check.requires_registered_pid_in_xml("registered", None)
    assert not reception_check.requires_registered_pid_in_xml("registered", "xml")
    assert not reception_check.requires_registered_pid_in_xml(None, None)


def test_requires_article_status_update_on_reception():
    article = object()
    assert reception_check.requires_article_status_update_on_reception(
        package_double(article=article)
    )
    assert not reception_check.requires_article_status_update_on_reception(
        package_double(article=article, change_role=choices.CPR_ORIGINAL)
    )
    assert not reception_check.requires_article_status_update_on_reception(
        package_double()
    )
