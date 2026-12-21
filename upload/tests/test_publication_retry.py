from io import StringIO
from unittest.mock import patch

import pytest
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse
from django.utils.html import escape

from collection.models import Collection
from journal.models import Journal, JournalCollection, OfficialJournal
from team.management.commands.create_user_groups import Command
from team.models import CollectionTeamMember, JournalTeamMember, TeamRole
from upload import choices, flow_checks
from upload.models import Package, UploadProcResult
from upload.publication_results import (
    PUBLICATION_ATTEMPT_PREFIX,
    PUBLICATION_FAILED,
    destination_result,
    record_publication_results,
)
from upload.views.publication import retry_publication


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status, purpose, expected_state",
    [
        (choices.PACKAGE_STATUS_READY_TO_PUBLISH, "PUBLIC", "blocked"),
        (choices.PACKAGE_STATUS_PENDING_CORRECTION, "QA", "failed"),
    ],
)
def test_publication_failure_and_retry_keep_authorization(
    client,
    django_user_model,
    django_capture_on_commit_callbacks,
    status,
    purpose,
    expected_state,
):
    Command().handle(stdout=StringIO(), sync_users=False)
    user = django_user_model.objects.create_user(username="coordinator", is_staff=True)
    official = OfficialJournal.objects.create(title="Journal", creator=user)
    journal = Journal.objects.create(
        official_journal=official, journal_acron="test", creator=user
    )
    JournalTeamMember.objects.create(
        user=user,
        journal=journal,
        role=TeamRole.MANAGER,
        is_active_member=True,
        creator=user,
    )
    collection = Collection.objects.create(acron="scl", name="Collection", creator=user)
    journal_collection = JournalCollection.objects.create(
        journal=journal,
        collection=collection,
        creator=user,
    )
    membership = CollectionTeamMember.objects.create(
        user=user,
        collection=collection,
        role=TeamRole.MANAGER,
        creator=user,
    )
    package = Package.objects.create(
        creator=user,
        journal=journal,
        status=status,
        qa_decision=status,
    )
    attempt = UploadProcResult.create(
        user, package, f"{PUBLICATION_ATTEMPT_PREFIX} scl {[purpose]}"
    )
    responses = (
        [destination_result("QA", {"completed": False})] if purpose == "QA" else []
    )
    attempt.finish(
        user,
        completed=False,
        detail={
            "websites": [purpose],
            "state": "failed",
            "publication": record_publication_results([purpose], responses),
        },
    )

    assert package.publication_situation(purpose)["state"] == expected_state
    client.force_login(user)
    url = reverse("upload:retry_publication")
    button_url = f"{url}?package_id={package.pk}&purpose={purpose}"
    inspect_url = reverse("wagtailsnippets_upload_package:inspect", args=[package.pk])
    list_url = reverse("wagtailsnippets_upload_package:list")
    label = (
        "Retry publishing in Production"
        if purpose == "PUBLIC"
        else "Retry publishing in QA"
    )

    overview = client.get(inspect_url, headers={"Accept-Language": "en"})
    assert label in overview.content.decode()
    assert escape(button_url) in overview.content.decode()
    assert url not in client.get(list_url).content.decode()

    with patch(
        "upload.views.publication.task_upload_workflow_publish_article.apply_async"
    ) as enqueue:
        assert client.get(button_url).status_code == 200
        other_purpose = "QA" if purpose == "PUBLIC" else "PUBLIC"
        stale_url = f"{url}?package_id={package.pk}&purpose={other_purpose}"
        assert client.post(stale_url, {"package_id": package.pk}).url == inspect_url
        enqueue.assert_not_called()
        with django_capture_on_commit_callbacks(execute=True):
            assert client.post(button_url, {"package_id": package.pk}).status_code == 302
        assert enqueue.call_args.kwargs["kwargs"]["websites"] == [purpose]
        assert enqueue.call_count == 1
        client.post(url, {"package_id": package.pk})
        assert enqueue.call_count == 1
    package.refresh_from_db()

    assert package.qa_decision == status
    assert package.public_ws_status == choices.UNRELEASED
    assert package.publication_situation(purpose)["state"] == "queued"
    assert url not in client.get(inspect_url).content.decode()
    membership.is_active_member = False
    membership.save()

    with patch(
        "upload.views.publication.task_upload_workflow_publish_article.apply_async"
    ) as enqueue:
        client.post(url, {"package_id": package.pk})
        enqueue.assert_not_called()
        membership.is_active_member = True
        membership.save()
        journal_collection.delete()
        request = RequestFactory().post(url, {"package_id": package.pk})
        request.user = django_user_model.objects.get(pk=user.pk)
        with pytest.raises(Http404):
            retry_publication(request)
        enqueue.assert_not_called()


def test_retry_explains_blocking_errors_before_checking_the_last_attempt(
    client, report_scope
):
    package = report_scope.package_1
    package.critical_errors = package.blocking_errors = 1
    package.status = choices.PACKAGE_STATUS_READY_TO_PUBLISH
    package.save(update_fields=["critical_errors", "blocking_errors", "status"])
    client.force_login(report_scope.superuser)

    response = client.post(
        reverse("upload:retry_publication"),
        {"package_id": package.pk},
        follow=True,
        headers={"Accept-Language": "en"},
    )
    assert b"Publication requires a valid exceptional approval for the collection." in response.content
    assert not package.upload_proc_result.filter(
        name__startswith=PUBLICATION_ATTEMPT_PREFIX
    ).exists()


@pytest.mark.parametrize("confirmed", [False, True], ids=["pending", "confirmed"])
def test_qa_retry_with_blocking_errors_only_reconciles_confirmed_publication(
    client, report_scope, django_capture_on_commit_callbacks, confirmed
):
    package = report_scope.package_1
    collection = report_scope.collection
    user = report_scope.superuser
    purpose = flow_checks.QA
    package.status = choices.PACKAGE_STATUS_READY_TO_PREVIEW
    package.qa_ws_status = choices.UNRELEASED
    package.blocking_errors = 1
    package.save(update_fields=["status", "qa_ws_status", "blocking_errors"])

    package.record_publication_dispatch(user, {collection.acron: [purpose]})
    attempt = UploadProcResult.create(user, package, f"{PUBLICATION_ATTEMPT_PREFIX} {[purpose]}")
    attempt.finish(
        user, completed=False, detail={"websites": [purpose], "state": PUBLICATION_FAILED}
    )
    if confirmed:
        confirmation = UploadProcResult.create(
            user, package, flow_checks.get_publication_operation_name(purpose, collection)
        )
        confirmation.finish(user, completed=True, detail={})

    client.force_login(user)
    url = reverse("upload:retry_publication") + f"?purpose={purpose}"
    with (
        patch("upload.views.publication.task_upload_workflow_publish_article.apply_async") as enqueue,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = client.post(url, {"package_id": package.pk})

    assert response.status_code == 302
    enqueue.assert_not_called()
    assert package.upload_proc_result.filter(name__startswith=PUBLICATION_ATTEMPT_PREFIX).count() == 1
    package.refresh_from_db()
    assert package.qa_ws_status == (choices.PUBLISHED if confirmed else choices.UNRELEASED)
