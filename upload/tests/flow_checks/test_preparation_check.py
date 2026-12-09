"""
Verificações da preparação do pacote para a publicação
(upload.flow_checks.preparation_check).
"""

from types import SimpleNamespace

import pytest

from upload.flow_checks import preparation_check


REGISTERED = SimpleNamespace(registered_in_core=True, valid_components=True)

UNREGISTERED = SimpleNamespace(registered_in_core=False, valid_components=True)


def test_requires_core_registration():
    assert preparation_check.requires_core_registration(
        SimpleNamespace(v3="v3"), UNREGISTERED
    )
    assert not preparation_check.requires_core_registration(
        SimpleNamespace(v3="v3"), REGISTERED
    )
    assert not preparation_check.requires_core_registration(
        SimpleNamespace(v3=None), None
    )


def test_preparation_checks():
    assert preparation_check.requires_qa_publication(False, True)
    assert not preparation_check.requires_qa_publication(False, False)
    assert preparation_check.is_registered_in_core(REGISTERED)
    assert not preparation_check.is_registered_in_core(None)


@pytest.mark.parametrize(
    "xml_file_changed, force_update, linked, sps_pkg, expected",
    [
        (
            False,
            False,
            True,
            dict(registered_in_core=True, valid_components=True),
            False,
        ),
        (True, False, True, dict(registered_in_core=True, valid_components=True), True),
        (False, True, True, dict(registered_in_core=True, valid_components=True), True),
        (
            False,
            False,
            False,
            dict(registered_in_core=True, valid_components=True),
            True,
        ),
        (
            False,
            False,
            True,
            dict(registered_in_core=False, valid_components=True),
            True,
        ),
        (
            False,
            False,
            True,
            dict(registered_in_core=True, valid_components=False),
            True,
        ),
    ],
)
def test_requires_sps_pkg_update(
    xml_file_changed, force_update, linked, sps_pkg, expected
):
    assert (
        preparation_check.requires_sps_pkg_update(
            xml_file_changed, force_update, linked, SimpleNamespace(**sps_pkg)
        )
        is expected
    )


def test_requires_article_update():
    sps_pkg = SimpleNamespace(id=1)
    assert preparation_check.requires_article_update(None, sps_pkg)
    assert preparation_check.requires_article_update(
        SimpleNamespace(sps_pkg_id=2), sps_pkg
    )
    assert not preparation_check.requires_article_update(
        SimpleNamespace(sps_pkg_id=1), sps_pkg
    )


def test_is_pid_v2_of_issue():
    assert preparation_check.is_pid_v2_of_issue(
        "S1234-56782024000100005", "1234-567820240001"
    )
    assert not preparation_check.is_pid_v2_of_issue(
        "S1234-56782024000100005", "4321-876520240001"
    )
    assert not preparation_check.is_pid_v2_of_issue(None, "1234-567820240001")
