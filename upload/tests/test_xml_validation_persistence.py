from unittest.mock import Mock

import pytest
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models.signals import post_save
from lxml import etree
from wagtail import hooks
from wagtail.tasks import update_reference_index_task

from upload import choices
from upload.models import Package, XMLError, XMLInfo
from upload.validation import xml_data_checker
from upload.validation.xml_data_checker import XMLDataChecker

RESULT = {
    "response": "OK",
    "message": "Figure checked",
    "title": "figure identifier",
    "item": "fig",
    "sub_item": "@id",
}


@pytest.fixture
def checker(db, monkeypatch, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    hooks.get_hooks("register_admin_viewset")
    user = get_user_model().objects.create_user(username="xml-depositor")
    package = Package.objects.create(creator=user, name="article")
    xml = etree.fromstring(b'<article xml:lang="en"><front/></article>')
    monkeypatch.setattr(
        Package, "xml_with_pre", property(lambda self: Mock(xmltree=xml, xmlpre=""))
    )
    return XMLDataChecker(package, None, None)


@pytest.fixture
def index_updates(checker, monkeypatch):
    task = Mock(wraps=update_reference_index_task)
    monkeypatch.setattr("core.utils.reference_index.update_reference_index_task", task)
    monkeypatch.setattr("wagtail.signal_handlers.update_reference_index_task", task)
    return task.enqueue


@pytest.mark.parametrize("failure", [False, True])
def test_validation_reindexes_once_after_commit(
    checker, index_updates, monkeypatch, django_capture_on_commit_callbacks, failure
):
    def results(*args):
        yield {"group": "fig", "items": [RESULT, {**RESULT, "response": "ERROR"}]}
        if failure:
            raise RuntimeError("Next validation group failed")

    monkeypatch.setattr(
        xml_data_checker.packtools_xml_data_checker, "validate_xml_content", results
    )
    with django_capture_on_commit_callbacks(execute=True):
        assert checker.validate() is (None if failure else True)
        index_updates.assert_not_called()

    index_updates.assert_called_once_with("upload", "package", str(checker.package.pk))
    assert XMLInfo.objects.filter(report__package=checker.package).count() == 1
    assert XMLError.objects.filter(report__package=checker.package).count() == 1
    if not failure:
        report = checker.package.xml_info_report.get()
        assert report.creation == choices.REPORT_CREATION_DONE
        assert report.file.storage.exists(report.file.name)

    index_updates.reset_mock()
    checker.package.save()
    index_updates.assert_called_once()


def test_rollback_discards_the_reindex_callback(
    checker, index_updates, monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(
        xml_data_checker.packtools_xml_data_checker,
        "validate_xml_content",
        lambda *args: iter([{"group": "fig", "items": [RESULT]}]),
    )
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError, match="Roll back the validation"):
            with transaction.atomic():
                checker.validate()
                raise RuntimeError("Roll back the validation")

    index_updates.assert_not_called()
    assert not XMLInfo.objects.filter(report__package=checker.package).exists()


@pytest.mark.parametrize("status", ["OK", "ERROR"])
def test_result_is_saved_once_with_all_fields(checker, status):
    model = XMLInfo if status == "OK" else XMLError
    result = {
        **RESULT,
        "response": status,
        "advice": "Use the expected identifier",
        "expected_value": "f1",
        "got_value": "figure1",
    }
    saved = []

    def record_save(sender, instance, created, **kwargs):
        saved.append((created, instance.report_id, instance.focus, instance.attribute))

    post_save.connect(record_save, sender=model)
    try:
        finding = checker._handle_result("fig", result, 0)
    finally:
        post_save.disconnect(record_save, sender=model)

    assert finding is not None
    finding.refresh_from_db()
    assert saved == [(True, finding.report_id, result["title"], "fig/@id")]
    assert finding.data == result
    if status != "OK":
        assert finding.advice == result["advice"]
        assert finding.expected_value == result["expected_value"]
        assert finding.got_value == result["got_value"]
        assert finding.reaction == choices.ER_REACTION_FIX


@pytest.mark.parametrize(
    "preferred_language, expected",
    [("pt-BR", "pt_BR"), ("es", "es"), ("en", "en"), ("", "pt_BR")],
)
def test_validation_uses_depositor_language_and_restores_english(
    checker, monkeypatch, preferred_language, expected
):
    from wagtail.users.models import UserProfile

    profile = UserProfile.get_for_user(checker.user)
    profile.preferred_language = preferred_language
    profile.save()

    locales = []
    monkeypatch.setattr(
        xml_data_checker.packtools_i18n, "set_locale", lambda lang: locales.append(lang)
    )
    monkeypatch.setattr(
        xml_data_checker.packtools_xml_data_checker,
        "validate_xml_content",
        lambda *args: iter([]),
    )

    assert checker.validate() is True
    # LANGUAGE_CODE do projeto é pt-BR; no fim, volta ao inglês do packtools
    assert locales == [expected, "en"]


def test_guide_is_kept_in_result_data(checker, monkeypatch):
    guide = "Without <permissions>, the reuse conditions are unknown."

    def results(*args):
        item = {**RESULT, "response": "CRITICAL", "guide": guide}
        yield {"group": "permissions", "items": [item]}

    monkeypatch.setattr(
        xml_data_checker.packtools_xml_data_checker, "validate_xml_content", results
    )
    assert checker.validate() is True
    assert XMLError.objects.get(report__package=checker.package).data["guide"] == guide
