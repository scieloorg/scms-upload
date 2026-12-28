import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from team.models import CollectionTeamMember, TeamRole
from upload import choices
from upload.models import (
    Package,
    PkgValidationResult,
    ValidationReport,
    XMLError,
    XMLErrorReport,
)


def test_mixed_journal_meta_report_accepts_responses_in_both_forms(
    report_scope, client, report_factory, result_factory
):
    report = report_factory(XMLErrorReport)
    report.title = "XML Error Report: journal-meta"
    report.save(update_fields=["title"])
    catalog = result_factory(
        report, XMLError, status=choices.VALIDATION_RESULT_BLOCKING,
        data={"expected_value_source": "catalog"},
    )
    warning = result_factory(report, XMLError, status=choices.VALIDATION_RESULT_WARNING)
    client.force_login(report_scope.company_user)
    url = reverse("upload:xml_error_report", args=[report.pk])
    edit_url = reverse("wagtailsnippets_upload_xmlerrorreport:edit", args=[report.pk])

    form = client.get(url).context["form"]
    assert f"reaction_{warning.pk}" in form.fields
    assert f"reaction_{catalog.pk}" in form.fields
    assert client.get(edit_url).status_code == 200

    responses = {
        f"reaction_{warning.pk}": choices.ER_REACTION_FIX,
        f"reaction_{catalog.pk}": choices.ER_REACTION_NOT_TO_FIX,
    }
    assert client.post(url, responses).status_code == 302
    catalog.refresh_from_db()
    warning.refresh_from_db()
    assert catalog.reaction == choices.ER_REACTION_NOT_TO_FIX
    assert warning.reaction == choices.ER_REACTION_FIX


def test_critical_finding_closes_review_at_the_end_of_validation(
    report_scope, client, report_factory, result_factory
):
    package = report_scope.package_1
    report = report_factory(XMLErrorReport)
    critical = result_factory(
        report, XMLError, status=choices.VALIDATION_RESULT_CRITICAL
    )
    warning_report = report_factory(XMLErrorReport)
    warning = result_factory(
        warning_report, XMLError, status=choices.VALIDATION_RESULT_WARNING
    )

    with pytest.raises(PermissionDenied):
        report.save_responses(
            {critical.pk: choices.ER_REACTION_NOT_TO_FIX}, report_scope.superuser
        )

    package.finish_reception()
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE
    assert not package.can_finish_deposit
    warning_report.refresh_from_db()
    assert warning_report.review_is_waived

    client.force_login(report_scope.superuser)
    url = reverse("upload:xml_error_report", args=[warning_report.pk])
    assert not client.get(url).context["can_respond"]
    with pytest.raises(PermissionDenied):
        warning_report.save_responses(
            {warning.pk: choices.ER_REACTION_FIX}, report_scope.superuser
        )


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


def test_review_access_follows_current_delegation(
    report_scope, client, report_factory, result_factory, django_user_model
):
    package = report_scope.package_1
    producer = report_scope.company_user
    reviewer = django_user_model.objects.create_user(username="collection-manager")
    CollectionTeamMember.objects.create(
        user=reviewer,
        collection=report_scope.collection,
        role=TeamRole.MANAGER,
        creator=report_scope.superuser,
    )
    report = report_factory(XMLErrorReport)
    finding = result_factory(report, XMLError)
    report_url = reverse("upload:xml_error_report", args=[report.pk])
    edit_url = reverse("wagtailsnippets_upload_xmlerrorreport:edit", args=[report.pk])
    data = {f"reaction_{finding.pk}": choices.ER_REACTION_NOT_TO_FIX}
    denied_url = reverse("wagtailadmin_home")
    client.force_login(reviewer)

    assert client.get(report_url).context["form"] is None
    assert client.post(report_url, data).url == denied_url
    assert client.post(edit_url, {"xml_producer_ack": False}).url == denied_url

    Package.delegate_review(producer, package.pk, reviewer.pk, "")
    assert client.post(report_url, {**data, "complete_review": "on"}).url == report_url
    finding.refresh_from_db()
    assert finding.updated_by == reviewer

    Package.delegate_review(report_scope.superuser, package.pk, producer.pk, "")
    assert client.get(report_url).context["form"] is None
    with pytest.raises(PermissionDenied):
        report.save_responses({finding.pk: choices.ER_REACTION_FIX}, reviewer)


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
        (choices.ER_REACTION_FIX, choices.DOCUMENT_WORK_STATUS_WORKING),
        (
            choices.ER_REACTION_NOT_TO_FIX,
            choices.DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS,
        ),
    ],
)
def test_last_report_completion_determines_document_work(
    report_scope, client, report_factory, result_factory, answer, expected
):
    package = report_scope.package_1
    package.status = choices.PACKAGE_STATUS_PREVIEW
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
    assert (package in review) is (
        expected == choices.DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS
    )


def test_manual_finalization_waives_pending_reviews_after_declaring_correction(
    client, report_scope, report_factory, result_factory
):
    package = report_scope.package_1
    package.status = choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS
    package.save(update_fields=["status"])
    report = report_factory(XMLErrorReport)
    report.xml_producer_ack = None
    report.save(update_fields=["xml_producer_ack"])
    finding = result_factory(report, XMLError)
    producer = report_scope.company_user
    client.force_login(producer)
    url = reverse("upload:finish_deposit")

    response = client.post(url, {"package_id": package.pk})

    assert response.status_code == 302
    package.refresh_from_db()
    assert package.status == choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS

    report.save_responses({finding.pk: choices.ER_REACTION_NOT_TO_FIX}, producer)
    client.post(url, {"package_id": package.pk})
    package.refresh_from_db()
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_WORKING
    assert not package.xml_review_closed_for_resubmission

    completed = report_factory(XMLErrorReport)
    contested = result_factory(completed, XMLError)
    completed.save_responses(
        {contested.pk: choices.ER_REACTION_NOT_TO_FIX}, producer, complete_review=True
    )
    unanswered = result_factory(report_factory(XMLErrorReport), XMLError)
    report.save_responses({finding.pk: choices.ER_REACTION_FIX}, producer)
    package.refresh_from_db()
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_WORKING

    response = client.post(url, {"package_id": package.pk})

    assert response.status_code == 302
    package.refresh_from_db()
    assert package.status == choices.PACKAGE_STATUS_PENDING_CORRECTION
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE
    assert not package.is_error_review_finished

    report.refresh_from_db()
    completed.refresh_from_db()
    finding.refresh_from_db()
    unanswered.refresh_from_db()
    assert report.review_is_waived
    assert report.xml_producer_ack is None
    assert completed.xml_producer_ack is True
    assert not completed.review_is_waived
    assert finding.reaction == choices.ER_REACTION_FIX
    assert finding.updated_by == producer
    assert unanswered.updated_by is None

    report_url = reverse("upload:xml_error_report", args=[report.pk])
    detail = client.get(report_url, headers={"Accept-Language": "en"})
    assert detail.status_code == 200
    assert not detail.context["can_respond"]
    assert "Response waived" in detail.content.decode()
    assert client.post(
        report_url, {f"reaction_{finding.pk}": choices.ER_REACTION_NOT_TO_FIX}
    ).status_code == 302
    with pytest.raises(PermissionDenied):
        report.save_responses({finding.pk: choices.ER_REACTION_NOT_TO_FIX}, producer)

    overview = client.get(
        reverse("wagtailsnippets_upload_package:inspect", args=[package.pk])
    )
    assert overview.context["pending_review_count"] == 0
    assert overview.context["completed_review_count"] == 1
    assert overview.context["waived_review_count"] == 2


def test_manual_finalization_ignores_reports_outside_the_review(
    report_scope, report_factory, result_factory, monkeypatch
):
    package = report_scope.package_1
    producer = report_scope.company_user
    reviewed = report_factory(XMLErrorReport)
    finding = result_factory(reviewed, XMLError)
    reviewed.save_responses(
        {finding.pk: choices.ER_REACTION_NOT_TO_FIX}, producer, complete_review=True
    )
    report_factory(XMLErrorReport)
    unfinished = report_factory(XMLErrorReport, creation=choices.REPORT_CREATION_NONE)
    result_factory(
        unfinished, XMLError, reaction=choices.ER_REACTION_FIX, updated_by=producer
    )
    decisions = []
    monkeypatch.setattr(
        Package, "process_system_decision", lambda self, task: decisions.append(self.pk)
    )

    assert package.is_error_review_finished
    assert package.work_status == choices.DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS
    assert package.finish_deposit(task_upload_workflow_publish_article=None)
    assert decisions == [package.pk]
