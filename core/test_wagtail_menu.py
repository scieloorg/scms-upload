import pytest
from django.urls import reverse
from django.utils import translation
from wagtail.admin.menu import admin_menu


@pytest.mark.parametrize("language", ["en", "pt-br"])
def test_main_menu_order(rf, admin_user, language):
    request = rf.get("/admin/")
    request.user = admin_user

    with translation.override(language):
        assert [item.name for item in admin_menu.render_component(request)] == [
            "upload",
            "migration",
            "processing",
            "catalog",
            "pid-provider",
            "scheduled-tasks",
            "event-monitoring",
            "teams",
            "shared-settings",
            "system-administration",
            "help",
        ]


def test_menu_sections_and_moved_links(rf, admin_user):
    request = rf.get("/admin/")
    request.user = admin_user

    with translation.override("en"):
        menu = {
            item.name: item.menu_items for item in admin_menu.render_component(request)
        }

    assert [
        item.attrs["data-menu-section"]
        for item in menu["upload"]
        if "data-menu-section" in item.attrs
    ] == ["Workflow", "Reports", "Technical lookup", "Settings"]

    source_data = next(
        item
        for item in menu["migration"]
        if item.url == reverse("wagtailsnippets_migration_migrateddata:list")
    )
    assert source_data.attrs["aria-label"] == "Source files and data: Source data"
    assert menu["pid-provider"][-1].url == reverse(
        "wagtailsnippets_pid_provider_pidproviderconfig:list"
    )
    system = {item.name: item for item in menu["system-administration"]}
    assert system["documents"].url == reverse("wagtaildocs:index")
    assert {"users", "groups", "sites", "collections"} <= {
        item.name for item in system["settings"].menu_items
    }


@pytest.mark.django_db
def test_menu_hides_empty_operational_groups(rf, django_user_model):
    request = rf.get("/admin/")
    request.user = django_user_model.objects.create_user(
        username="staff", is_staff=True
    )

    assert [item.name for item in admin_menu.render_component(request)] == [
        "system-administration",
        "help",
    ]
