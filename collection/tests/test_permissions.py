import pytest

from collection.models import Collection, WebSiteConfiguration
from files_storage.models import MinioConfiguration
from migration.models import ClassicWebsiteConfiguration
from team.models import CollectionMembership
from team.policies.scopes import get_user_scope_ids


@pytest.fixture
def collections(admin_user):
    own = Collection.objects.create(acron="scl", creator=admin_user)
    other = Collection.objects.create(acron="psi", creator=admin_user)
    for collection in (own, other):
        WebSiteConfiguration.objects.create(
            collection=collection, creator=admin_user, enabled=True
        )
        ClassicWebsiteConfiguration.objects.create(
            collection=collection, creator=admin_user
        )
    MinioConfiguration.objects.create(
        name="MinIO", host="minio.example.com", bucket="root", creator=admin_user
    )
    return own, other


def test_only_active_memberships_grant_collection_scope(collections, django_user_model):
    own, other = collections
    user = django_user_model.objects.create_user(username="member")
    assert not get_user_scope_ids(user)["collection_list_ids"]

    CollectionMembership.objects.create(user=user, collection=own)
    CollectionMembership.objects.create(user=user, collection=other, is_active=False)

    assert get_user_scope_ids(user)["collection_list_ids"] == [own.pk]
