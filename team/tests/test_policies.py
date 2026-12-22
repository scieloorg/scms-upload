import json

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.urls import reverse
from wagtail.admin.menu import admin_menu
from wagtail.models import ModelLogEntry

from collection.models import Collection, WebSiteConfiguration
from collection.wagtail_hooks import WebSiteConfigurationViewSet
from journal.models import Journal, JournalCollection
from journal.wagtail_hooks import JournalCollectionViewSet
from team.models import (
    CollectionMembership,
    Company,
    CompanyMembership,
    JournalMembership,
)
from team.policies.membership import scope_memberships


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


def test_administrator_can_manage_memberships_without_editorial_access(
    client, collection_manager, django_user_model
):
    admin = django_user_model.objects.create_user(username="administrator")
    admin.groups.add(Group.objects.get(name="Administradores"))
    client.force_login(admin)

    assert scope_memberships(
        admin, CollectionMembership.objects.all(), "change"
    ).exists()
    assert client.get("/admin/groups/").status_code == 200
    assert client.get("/admin/upload/submissions/add/").status_code == 302
    assert not admin.has_perm("upload.publish_package")


def test_staff_flag_does_not_grant_group_access(collection_manager, client):
    manager, _ = collection_manager
    manager.is_staff = True
    manager.save()
    client.force_login(manager)

    assert client.get("/admin/groups/").status_code == 302
    assert client.get("/admin/snippets/").status_code == 403


def test_team_menu_keeps_account_links_restricted_to_group_administrators(
    collection_manager, rf, client
):
    manager, _ = collection_manager
    manager.user_permissions.add(
        Permission.objects.get(content_type__app_label="users", codename="change_user")
    )
    request = rf.get("/admin/")
    request.user = manager
    team_menu = next(
        item for item in admin_menu.render_component(request) if item.name == "teams"
    )

    assert {"users", "groups"}.isdisjoint(item.name for item in team_menu.menu_items)
    client.force_login(manager)
    assert client.get(reverse("wagtailusers_users:index")).status_code == 200


def test_journal_manager_can_select_a_company_before_its_first_contract(
    client, manager
):
    manager.groups.add(Group.objects.get(name="Gestores de periódico"))
    journal = Journal.objects.create(title="Managed", creator=manager)
    Journal.objects.create(title="Outside scope", creator=manager)
    JournalMembership.objects.create(user=manager, journal=journal)
    company = Company.objects.create(name="New company", creator=manager)
    client.force_login(manager)

    response = client.get(reverse("wagtailsnippets_team_journalcompanycontract:add"))
    fields = response.context["form"].fields
    assert list(fields["journal"].queryset) == [journal]
    assert list(fields["company"].queryset) == [company]


def test_company_manager_sees_only_own_company_in_selectors(client, manager):
    manager.groups.add(Group.objects.get(name="Gestores de empresa"))
    own = Company.objects.create(name="XML Beta", creator=manager)
    other = Company.objects.create(name="XML Alfa", creator=manager)
    CompanyMembership.objects.create(company=own, user=manager)
    client.force_login(manager)

    response = client.post("/admin/autocomplete/search/", {"type": "team.Company"})
    assert response.json()["items"] == [{"pk": own.pk, "title": own.name}]
    assert (
        client.get(
            "/admin/autocomplete/objects/",
            {"type": "team.Company", "pks": other.pk},
            follow=True,
        ).status_code
        == 404
    )
    assert (
        client.get(
            reverse("wagtailsnippets_team_journalcompanycontract:add")
        ).status_code
        == 302
    )


def test_team_manager_cannot_select_superuser(client, collection_manager, admin_user):
    manager, _ = collection_manager
    client.force_login(manager)
    response = client.post(
        "/admin/autocomplete/search/",
        {"type": "users.User", "query": admin_user.username},
    )
    assert response.json()["items"] == []
    response = client.get(reverse("wagtailsnippets_team_collectionmembership:add"))
    assert admin_user not in response.context["form"].fields["user"].queryset


def test_collection_filters_and_selectors_respect_membership(
    client, collection_manager
):
    manager, collection = collection_manager
    Collection.objects.create(acron="psi", name="PePSIC", creator=manager)
    client.force_login(manager)

    response = client.get(reverse("wagtailsnippets_team_collectionmembership:list"))
    field = response.context["filters"].form.fields["collection"]
    assert list(field.queryset) == [collection]

    options = client.post(
        "/admin/autocomplete/search/", {"type": "collection.Collection"}
    ).json()["items"]
    assert [option["pk"] for option in options] == [collection.pk]


def test_shared_journal_does_not_expand_collection_list_or_form_scope(
    collection_manager, rf
):
    manager, own = collection_manager
    other = Collection.objects.create(acron="other", creator=manager)
    journal = Journal.objects.create(title="Shared", creator=manager)
    own_link = JournalCollection.objects.create(
        journal=journal, collection=own, creator=manager
    )
    JournalCollection.objects.create(journal=journal, collection=other, creator=manager)
    request = rf.get("/")
    request.user = manager
    viewset = JournalCollectionViewSet()

    assert list(viewset.get_queryset(request)) == [own_link]

    form = viewset.get_form_class()(for_user=manager)
    assert list(form.fields["collection"].queryset) == [own]
    assert form.fields["collection"].required
    assert form.fields["journal"].required


def test_instance_administrator_manages_sites_without_collection_membership(
    manager, rf
):
    manager.groups.add(Group.objects.get(name="Administradores"))
    sites = []
    for acron in ("scl", "psi"):
        collection = Collection.objects.create(acron=acron, creator=manager)
        sites.append(
            WebSiteConfiguration.objects.create(
                collection=collection, creator=manager, enabled=True
            )
        )
    request = rf.get("/")
    request.user = manager
    viewset = WebSiteConfigurationViewSet()

    assert set(viewset.get_queryset(request)) == set(sites)

    form = viewset.get_form_class()(for_user=manager)
    assert set(form.fields["collection"].queryset) == {
        site.collection for site in sites
    }
    assert not CollectionMembership.objects.filter(user=manager).exists()


def test_membership_form_and_search_exclude_group_and_direct_administrators(
    collection_manager, client, django_user_model
):
    manager, _ = collection_manager
    allowed = django_user_model.objects.create_user(username="candidate-member")
    group_admin = django_user_model.objects.create_user(
        username="candidate-group-admin"
    )
    group_admin.groups.add(Group.objects.get(name="Administradores"))
    direct_admin = django_user_model.objects.create_user(
        username="candidate-direct-admin"
    )
    direct_admin.user_permissions.add(
        Permission.objects.get(content_type__app_label="auth", codename="change_group")
    )
    django_user_model.objects.create_user(
        username="candidate-inactive", is_active=False
    )
    client.force_login(manager)

    response = client.post(
        "/admin/autocomplete/search/", {"type": "users.User", "query": "candidate"}
    )
    assert [item["pk"] for item in response.json()["items"]] == [allowed.pk]

    response = client.get(reverse("wagtailsnippets_team_collectionmembership:add"))
    users = response.context["form"].fields["user"].queryset
    assert allowed in users
    assert group_admin not in users
    assert direct_admin not in users
