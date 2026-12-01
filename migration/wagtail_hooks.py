from django.urls import include, path
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from config.menu import get_menu_order
from core.admin_menu import SectionedSnippetViewSetGroup
from core.users.permission_policies import TeamScopedSnippetViewSetMixin
from core.views import CommonControlFieldViewSet
from migration.models import (
    ClassicWebsiteConfiguration,
    IdFileRecord,
    MigratedArticle,
    MigratedData,
    MigratedFile,
    MigratedIssue,
    MigratedJournal,
)
from proc.wagtail_hooks import ProblemReportViewSet


class ClassicWebsiteConfigurationViewSet(
    TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet
):
    model = ClassicWebsiteConfiguration
    collection_field = "collection"
    menu_label = _("Classic Website Configuration")
    menu_icon = "doc-full"
    menu_order = 100
    add_to_settings_menu = False

    list_display = [
        "collection",
        "created",
        "updated",
        "updated_by",
    ]
    list_filter = [
        "collection",
    ]
    search_fields = ["collection__acron", "collection__name"]


class MigratedDataViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
    model = MigratedData
    collection_field = "collection"
    menu_label = _("Source data")
    menu_icon = "doc-full"
    menu_order = 300
    add_to_settings_menu = False
    inspect_view_enabled = True

    list_per_page = 10
    list_display = [
        "pid",
        "collection",
        "content_type",
        "migration_status",
        "isis_updated_date",
        "updated",
        "created",
    ]
    list_filter = [
        "migration_status",
        "content_type",
        "collection",
    ]
    search_fields = ["pid", "collection__acron", "collection__name"]
    inspect_view_fields = [
        "updated",
        "created",
        "content_type",
        "migration_status",
        "isis_created_date",
        "isis_updated_date",
        "data",
    ]


class MigratedArticleViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
    model = MigratedArticle
    collection_field = "collection"
    menu_label = _("Migrated articles")
    menu_icon = "doc-full"
    menu_order = 300
    add_to_settings_menu = False
    inspect_view_enabled = True

    list_per_page = 10
    list_display = [
        "pid",
        "collection",
        "migration_status",
        "file_type",
        "isis_updated_date",
        "updated",
        "created",
    ]
    list_filter = [
        "file_type",
        "migration_status",
        "collection",
    ]
    search_fields = ["pid", "collection__acron", "collection__name"]
    inspect_view_fields = [
        "updated",
        "created",
        "migration_status",
        "isis_created_date",
        "isis_updated_date",
        "data",
    ]


class MigratedJournalViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
    model = MigratedJournal
    collection_field = "collection"
    menu_label = _("Migrated journals")
    menu_icon = "doc-full"
    menu_order = 300
    add_to_settings_menu = False
    inspect_view_enabled = True

    list_per_page = 10
    list_display = [
        "pid",
        "collection",
        "migration_status",
        "isis_updated_date",
        "updated",
        "created",
    ]
    list_filter = [
        "migration_status",
        "collection",
    ]
    search_fields = ["pid", "collection__acron", "collection__name"]
    inspect_view_fields = [
        "updated",
        "created",
        "migration_status",
        "isis_created_date",
        "isis_updated_date",
        "data",
    ]


class MigratedIssueViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
    model = MigratedIssue
    collection_field = "collection"
    menu_label = _("Migrated issues")
    menu_icon = "doc-full"
    menu_order = 300
    add_to_settings_menu = False
    inspect_view_enabled = True

    list_per_page = 10
    list_display = [
        "pid",
        "collection",
        "migration_status",
        "isis_updated_date",
        "updated",
        "created",
    ]
    list_filter = [
        "migration_status",
        "collection",
    ]
    search_fields = ["pid", "collection__acron", "collection__name"]
    inspect_view_fields = [
        "updated",
        "created",
        "migration_status",
        "isis_created_date",
        "isis_updated_date",
        "data",
    ]


class MigratedFileViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
    model = MigratedFile
    collection_field = "collection"
    menu_label = _("Migrated files")
    menu_icon = "doc-full"
    menu_order = 300
    add_to_settings_menu = False
    inspect_view_enabled = True

    list_per_page = 10
    list_display = [
        "original_path",
        "collection",
        "created",
        "updated",
    ]
    list_filter = [
        "collection",
    ]
    search_fields = [
        "original_path",
        "collection__acron",
        "collection__name",
    ]
    inspect_view_fields = [
        "collection",
        "original_path",
        "file",
        "created",
        "updated",
    ]


class IdFileRecordViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
    model = IdFileRecord
    collection_field = "parent__collection"
    menu_label = _(".id records")
    menu_icon = "doc-full"
    menu_order = 300
    add_to_settings_menu = False

    list_per_page = 10
    list_display = [
        "item_pid",
        "item_type",
        "parent__journal_acron",
        "todo",
        "updated",
        "created",
    ]
    list_filter = [
        "item_type",
        "todo",
        "parent__collection",
        "parent__journal_acron",
    ]
    search_fields = [
        "item_pid",
        "parent__journal_acron",
        "parent__collection__acron",
        "parent__collection__name",
    ]


class MigratedRecordsViewSetGroup(SnippetViewSetGroup):
    menu_label = _("Migrated records")
    menu_name = "migration-records"
    add_to_admin_menu = False
    items = (MigratedJournalViewSet, MigratedIssueViewSet, MigratedArticleViewSet)


class MigrationSourceViewSetGroup(SnippetViewSetGroup):
    menu_label = _("Source files and data")
    menu_name = "migration-source"
    add_to_admin_menu = False
    items = (MigratedFileViewSet, IdFileRecordViewSet, MigratedDataViewSet)


class MigrationDiagnosticsViewSetGroup(SnippetViewSetGroup):
    menu_label = _("Diagnostics")
    menu_name = "migration-diagnostics"
    add_to_admin_menu = False
    items = (ProblemReportViewSet,)


class MigrationSettingsViewSetGroup(SnippetViewSetGroup):
    menu_label = _("Settings")
    menu_name = "migration-settings"
    add_to_admin_menu = False
    items = (ClassicWebsiteConfigurationViewSet,)


class MigrationViewSetGroup(SectionedSnippetViewSetGroup):
    menu_label = _("Classic site migration")
    menu_name = "migration"
    menu_icon = "folder-open-inverse"
    menu_order = get_menu_order("migration")
    items = (
        MigratedRecordsViewSetGroup,
        MigrationSourceViewSetGroup,
        MigrationDiagnosticsViewSetGroup,
        MigrationSettingsViewSetGroup,
    )

register_snippet(MigrationViewSetGroup)


@hooks.register("register_admin_urls")
def register_disclosure_url():
    return [
        path("migration/", include("migration.urls", namespace="migration")),
    ]
