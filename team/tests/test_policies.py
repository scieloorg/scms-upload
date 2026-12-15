import json

import pytest
from django.core.management import call_command
from django.urls import reverse
from wagtail.models import ModelLogEntry

from team.models import (
    CollectionMembership,
)


@pytest.fixture
def manager(db, django_user_model):
    call_command("create_user_groups")
    return django_user_model.objects.create_user(username="manager")


@pytest.fixture
def collection_manager(manager):
    manager.groups.add(Group.objects.get(name="Gestores de coleção"))
    collection = Collection.objects.create(acron="scl", name="Brasil", creator=manager)
    CollectionMembership.objects.create(collection=collection, user=manager)
    return manager, collection


def test_manager_can_disable_only_memberships_in_own_collection(
    client, collection_manager, django_user_model
):
    manager, collection = collection_manager
    user = django_user_model.objects.create_user(username="member")
    member = CollectionMembership.objects.create(collection=collection, user=user)
    other = Collection.objects.create(acron="psi", name="Pepsic", creator=manager)
    outside = CollectionMembership.objects.create(collection=other, user=user)
    client.force_login(manager)
    data = {
        "collection": json.dumps({"pk": collection.pk}),
        "user": json.dumps({"pk": user.pk}),
    }
    edit = "wagtailsnippets_team_collectionmembership:edit"

    assert (
        client.post(reverse(edit, args=[outside.pk]), data, follow=True).status_code
        == 404
    )
    assert client.post(reverse(edit, args=[member.pk]), data).status_code == 302
    member.refresh_from_db()
    assert not member.is_active
    assert ModelLogEntry.objects.filter(
        action="team.deactivate_membership", user=manager
    ).exists()
