import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command

from collection.models import Collection, WebSiteConfiguration
from collection.wagtail_hooks import CollectionViewSet, WebSiteConfigurationViewSet
from files_storage.models import MinioConfiguration
from files_storage.wagtail_hooks import MinioConfigurationViewSet
from migration.models import ClassicWebsiteConfiguration
from migration.wagtail_hooks import ClassicWebsiteConfigurationViewSet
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


@pytest.mark.parametrize("group", ["Gestores de coleção", "Membros de coleção"])
def test_team_sees_own_collection_and_sites_and_shared_storage(
    collections, group, django_user_model, rf
):
    own, _ = collections
    call_command("create_user_groups")
    request = rf.get("/")
    request.user = django_user_model.objects.create_user(username="member")
    request.user.groups.add(Group.objects.get(name=group))
    CollectionMembership.objects.create(user=request.user, collection=own)

    assert list(CollectionViewSet().get_queryset(request)) == [own]
    for viewset in (WebSiteConfigurationViewSet, ClassicWebsiteConfigurationViewSet):
        assert viewset().get_queryset(request).get().collection == own
    assert MinioConfigurationViewSet().get_queryset(request).get().name == "MinIO"


@pytest.mark.parametrize(
    "viewset",
    [
        CollectionViewSet,
        WebSiteConfigurationViewSet,
        ClassicWebsiteConfigurationViewSet,
        MinioConfigurationViewSet,
    ],
)
def test_superuser_sees_all_records_and_user_without_access_sees_none(
    collections, viewset, admin_user, django_user_model, rf
):
    request = rf.get("/")
    request.user = admin_user
    assert set(viewset().get_queryset(request)) == set(viewset.model.objects.all())

    request.user = django_user_model.objects.create_user(username="unrelated")
    assert not viewset().get_queryset(request).exists()
