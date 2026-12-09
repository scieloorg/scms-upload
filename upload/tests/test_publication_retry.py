from io import StringIO
from unittest.mock import patch

import pytest
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse
from wagtail.admin.widgets import Button

from collection.models import Collection
from journal.models import Journal, JournalCollection, OfficialJournal
from team.management.commands.create_user_groups import Command
from team.models import CollectionTeamMember, JournalTeamMember, TeamRole
from upload import choices
from upload.admin_buttons import get_package_action_buttons
from upload.models import Package, UploadProcResult
from upload.publication_results import (
    PUBLICATION_ATTEMPT_PREFIX,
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
    inspect_url = reverse("wagtailsnippets_upload_package:inspect", args=[package.pk])
    button_url = f"{url}?package_id={package.pk}"
    buttons = get_package_action_buttons(user, package, Button)
    assert button_url in {button.url for button in buttons}

    with patch(
        "upload.views.publication.task_upload_workflow_publish_article.apply_async"
    ) as enqueue:
        assert client.get(url, {"package_id": package.pk}).status_code == 200
        other_purpose = "QA" if purpose == "PUBLIC" else "PUBLIC"
        stale_url = f"{url}?package_id={package.pk}&purpose={other_purpose}"
        assert client.post(stale_url, {"package_id": package.pk}).url == inspect_url
        enqueue.assert_not_called()
        with django_capture_on_commit_callbacks(execute=True):
            assert client.post(url, {"package_id": package.pk}).status_code == 302
        assert enqueue.call_args.kwargs["kwargs"]["websites"] == [purpose]
        assert enqueue.call_count == 1
        client.post(url, {"package_id": package.pk})
        assert enqueue.call_count == 1
    package.refresh_from_db()

    assert package.qa_decision == status
    assert package.public_ws_status == choices.UNRELEASED
    assert package.publication_situation(purpose)["state"] == "queued"
    buttons = get_package_action_buttons(user, package, Button)
    assert button_url not in {button.url for button in buttons}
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
