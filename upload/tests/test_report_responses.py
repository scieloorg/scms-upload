import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from upload import choices
from upload.models import PkgValidationResult, ValidationReport, XMLError, XMLErrorReport


def test_responses_only_save_the_filtered_page(
    report_scope, client, report_factory, result_factory
):
    report = report_factory(XMLErrorReport)
    results = [
        result_factory(
            report, XMLError, reaction=choices.ER_REACTION_FIX,
            status=choices.VALIDATION_RESULT_WARNING, message="Keep diagnostic",
        )
        for _ in range(21)
    ]
    excluded = result_factory(report, XMLError, reaction=choices.ER_REACTION_NOT_TO_FIX)
    client.force_login(report_scope.superuser)
    url = reverse("upload:xml_error_report", args=[report.pk])
    url += f"?reaction={choices.ER_REACTION_FIX}&status=WARNING&p=1"
    response = client.get(url)

    assert len(response.context["form"].fields) == 20
    assert 'id="report-responses"' in response.content.decode()
    data = {
        f"reaction_{result.pk}": choices.ER_REACTION_IMPOSSIBLE_TO_FIX
        for result in results[:20]
    }
    tampered = {**data, f"reaction_{results[-1].pk}": choices.ER_REACTION_NOT_TO_FIX}

    assert client.post(url, tampered).status_code == 400
    response = client.post(url, data)

    assert response.status_code == 302
    assert response.url == url
    for result in results[:20]:
        result.refresh_from_db()
        assert result.reaction == choices.ER_REACTION_IMPOSSIBLE_TO_FIX
        assert result.updated_by == report_scope.superuser
        assert result.status == choices.VALIDATION_RESULT_WARNING
        assert result.message == "Keep diagnostic"
    results[-1].refresh_from_db()
    excluded.refresh_from_db()
    report.refresh_from_db()

    assert results[-1].reaction == choices.ER_REACTION_FIX
    assert excluded.reaction == choices.ER_REACTION_NOT_TO_FIX
    assert report.updated_by == report_scope.superuser
    assert not report.xml_producer_ack


def test_responses_reject_tampered_ids_and_invalid_choices_atomically(
    report_scope, client, report_factory, result_factory
):
    report = report_factory(XMLErrorReport)
    result = result_factory(report, XMLError, reaction=choices.ER_REACTION_FIX)
    other = result_factory(report_factory(XMLErrorReport), XMLError)
    outside = result_factory(
        report_factory(XMLErrorReport, package=report_scope.package_2), XMLError
    )
    client.force_login(report_scope.superuser)
    url = reverse("upload:xml_error_report", args=[report.pk])
    valid = {f"reaction_{result.pk}": choices.ER_REACTION_NOT_TO_FIX}
    for extra in (other.pk, outside.pk, 999999):
        assert client.post(url, {**valid, f"reaction_{extra}": choices.ER_REACTION_FIX}).status_code == 400

    assert client.post(url, {f"reaction_{result.pk}": "forged"}).status_code == 400
    with pytest.raises(ValidationError):
        report.save_responses(
            {result.pk: choices.ER_REACTION_NOT_TO_FIX, other.pk: choices.ER_REACTION_FIX},
            report_scope.superuser,
        )
    second = result_factory(report, XMLError, reaction=choices.ER_REACTION_FIX)

    with pytest.raises(ValidationError):
        report.save_responses(
            {result.pk: choices.ER_REACTION_NOT_TO_FIX, second.pk: "forged"},
            report_scope.superuser,
        )
    second.refresh_from_db()

    assert second.reaction == choices.ER_REACTION_FIX
    result.refresh_from_db()

    assert result.reaction == choices.ER_REACTION_FIX


def test_responses_reject_wip_and_report_changed(
    report_scope, client, report_factory, result_factory, monkeypatch
):
    report = report_factory(XMLErrorReport, creation=choices.REPORT_CREATION_WIP)
    result = result_factory(report, XMLError, reaction=choices.ER_REACTION_FIX)
    client.force_login(report_scope.superuser)
    url = reverse("upload:xml_error_report", args=[report.pk])
    data = {f"reaction_{result.pk}": choices.ER_REACTION_NOT_TO_FIX}
    denied = client.post(url, data)

    assert denied.status_code == 302
    assert denied.url == reverse("wagtailadmin_home")
    result.refresh_from_db()

    assert result.reaction == choices.ER_REACTION_FIX
    report.creation = choices.REPORT_CREATION_DONE
    report.save()
    save_responses = XMLErrorReport.save_responses

    def changed(self, responses, user):
        XMLErrorReport.objects.filter(pk=self.pk).update(creation=choices.REPORT_CREATION_WIP)
        return save_responses(self, responses, user)

    monkeypatch.setattr(XMLErrorReport, "save_responses", changed)
    response = client.post(url, data)

    assert response.status_code == 409
    assert response.context["form"].non_field_errors().as_data()[0].code == "report_changed"
    result.refresh_from_db()

    assert result.reaction == choices.ER_REACTION_FIX


def test_restarting_a_report_preserves_findings_from_other_reports(
    report_scope, report_factory, result_factory
):
    first = report_factory(ValidationReport)
    first.title = "Files"
    first.save()
    second = report_factory(ValidationReport)
    second.title = "Document identity"
    second.save()
    replaced = result_factory(first, PkgValidationResult, message="Old file finding")
    retained = result_factory(second, PkgValidationResult, message="Authorship changed")
    ValidationReport.create_or_update(
        report_scope.superuser,
        first.package,
        first.title,
        first.category,
        reset_validations=True,
    )

    assert not PkgValidationResult.objects.filter(pk=replaced.pk).exists()
    assert (
        PkgValidationResult.objects.get(pk=retained.pk).message == "Authorship changed"
    )


@pytest.mark.parametrize(
    "answer, expected",
    [
        (choices.ER_REACTION_FIX, choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE),
        (choices.ER_REACTION_NOT_TO_FIX, choices.DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS),
    ],
)
def test_last_report_completion_determines_document_work(
    report_scope, client, report_factory, result_factory, answer, expected
):
    package = report_scope.package_1
    package.status = choices.PS_PREVIEW
    package.qa_ws_status = choices.PUBLISHED
    package.save(update_fields=["status", "qa_ws_status"])
    first, last = [report_factory(XMLErrorReport) for _ in range(2)]
    first_finding = result_factory(first, XMLError)
    last_finding = result_factory(last, XMLError)
    producer = report_scope.company_user

    first.save_responses(
        {first_finding.pk: choices.ER_REACTION_NOT_TO_FIX}, producer, complete_review=True
    )
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_WORKING
    listing = reverse("wagtailsnippets_upload_package:list")
    client.force_login(report_scope.analyst_user)
    assert package in client.get(listing, {"queue": "all"}).context["object_list"]
    assert package not in client.get(listing, {"queue": "review"}).context["object_list"]

    client.force_login(producer)
    response = client.post(
        reverse("upload:xml_error_report", args=[last.pk]),
        {f"reaction_{last_finding.pk}": answer, "complete_review": "on"},
    )

    assert response.status_code == 302
    package.refresh_from_db()
    assert (package.work_status, package.qa_ws_status) == (expected, choices.PUBLISHED)

    client.force_login(report_scope.analyst_user)
    review = client.get(listing, {"queue": "review"}).context["object_list"]
    assert (package in review) is (expected == choices.DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS)
