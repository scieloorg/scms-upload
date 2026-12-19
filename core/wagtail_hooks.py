from copy import copy

from django.templatetags.static import static
from django.urls import path
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.admin.menu import Menu, SubmenuMenuItem
from wagtail.admin.navigation import get_site_for_user
from wagtail.admin.site_summary import SummaryItem
from wagtail.contrib.settings.registry import SettingMenuItem
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSetGroup

from article.models import Article
from article.wagtail_hooks import ArticleSnippetViewSet, ArticleWebPageSnippetViewSet
from collection.models import Collection
from collection.wagtail_hooks import CollectionViewSet, WebSiteConfigurationViewSet
from core.users.settings_views import SettingsSummaryMenuItem, settings_summary
from files_storage.wagtail_hooks import MinioConfigurationViewSet
from issue.wagtail_hooks import IssueSnippetViewSet, TOCSnippetViewSet
from journal.models import Journal
from journal.wagtail_hooks import JournalCollectionViewSet, JournalViewSet
from pid_provider.models import PidProviderSetting
from pid_provider.wagtail_hooks import PidProviderConfigViewSet
from team.permissions import CHANGE_GROUP_PERMISSION
from upload.models import UploadSetting

MAIN_MENU_ORDER = (
    "catalog",
    "upload",
    "migration",
    "processing",
    "pid-provider",
    "teams",
    "shared-settings",
    "scheduled-tasks",
    "event-monitoring",
    "system-administration",
)
MAIN_MENU_POSITIONS = {name: order for order, name in enumerate(MAIN_MENU_ORDER)}
MAIN_MENU_POSITIONS["help"] = len(MAIN_MENU_ORDER) + 1

SYSTEM_MENU_LABELS = {
    "explorer": None,
    "images": None,
    "documents": _("Site files"),
    "snippets": None,
    "reports": _("Wagtail reports"),
    "settings": None,
}


class CatalogViewSetGroup(SnippetViewSetGroup):
    menu_label = _("Catalog")
    menu_name = "catalog"
    items = (
        CollectionViewSet,
        JournalViewSet,
        IssueSnippetViewSet,
        ArticleSnippetViewSet,
        JournalCollectionViewSet,
        TOCSnippetViewSet,
        ArticleWebPageSnippetViewSet,
    )


class SharedSettingsViewSetGroup(SnippetViewSetGroup):
    menu_label = _("Shared settings")
    menu_name = "shared-settings"
    menu_icon = "cogs"
    items = (
        WebSiteConfigurationViewSet,
        MinioConfigurationViewSet,
        PidProviderConfigViewSet,
    )

    def get_menu_item(self, order=None):
        item = super().get_menu_item(order=order)
        audit = SettingMenuItem(PidProviderSetting)
        audit.label = _("PID registration audit")
        item.menu = Menu(
            items=[*item.menu.initial_menu_items, audit, SettingsSummaryMenuItem()]
        )
        return item


@hooks.register("construct_settings_menu")
def remove_shared_settings_from_system_menu(_request, items):
    items[:] = [
        item
        for item in items
        if getattr(item, "model", None) not in (PidProviderSetting, UploadSetting)
    ]


@hooks.register("register_admin_urls")
def global_settings_urls():
    return [path("settings-summary/", settings_summary, name="global_settings_summary")]


register_snippet(CatalogViewSetGroup)
register_snippet(SharedSettingsViewSetGroup)


@hooks.register("construct_homepage_summary_items", order=1)
def remove_all_summary_items(_request, items):
    items.clear()


class CollectionSummaryItem(SummaryItem):
    order = 100
    template_name = "wagtailadmin/summary_items/collection_summary_item.html"

    def get_context_data(self, _parent_context):
        site_details = get_site_for_user(self.request.user)
        total_collection = Collection.objects.count()
        return {
            "total_collection": total_collection,
            "site_name": site_details["site_name"],
        }

    def is_shown(self):
        return True


class JournalSummaryItem(SummaryItem):
    order = 200
    template_name = "wagtailadmin/summary_items/journal_summary_item.html"

    def get_context_data(self, _parent_context):
        site_details = get_site_for_user(self.request.user)
        total_journal = Journal.objects.all().count()
        return {
            "total_journal": total_journal,
            "site_name": site_details["site_name"],
        }

    def is_shown(self):
        return True


class ArticleSummaryItem(SummaryItem):
    order = 300
    template_name = "wagtailadmin/summary_items/article_summary_item.html"

    def get_context_data(self, _parent_context):
        site_details = get_site_for_user(self.request.user)
        total_article = Article.objects.all().count()
        return {
            "total_article": total_article,
            "site_name": site_details["site_name"],
        }


@hooks.register("construct_homepage_summary_items", order=2)
def add_items_summary_items(request, items):
    items.append(CollectionSummaryItem(request))
    items.append(JournalSummaryItem(request))
    items.append(ArticleSummaryItem(request))


@hooks.register("construct_main_menu")
def remove_menu_items(request, menu_items):
    user = request.user

    if not user.has_perm(CHANGE_GROUP_PERMISSION):
        menu_items[:] = [
            item
            for item in menu_items
            if item.name not in SYSTEM_MENU_LABELS and item.name != "help"
        ]


@hooks.register("construct_main_menu", order=1)
def organize_menu_items(_request, menu_items):
    system_items = []
    remaining_items = []
    system_positions = {name: order for order, name in enumerate(SYSTEM_MENU_LABELS)}

    for item in menu_items:
        item = copy(item)
        if item.name in SYSTEM_MENU_LABELS:
            item.label = SYSTEM_MENU_LABELS[item.name] or item.label
            item.order = system_positions[item.name]
            system_items.append(item)
        else:
            item.order = MAIN_MENU_POSITIONS.get(item.name, len(MAIN_MENU_ORDER))
            remaining_items.append(item)

    if system_items:
        remaining_items.append(
            SubmenuMenuItem(
                _("System administration"),
                Menu(items=system_items),
                name="system-administration",
                icon_name="cogs",
                order=MAIN_MENU_POSITIONS["system-administration"],
            )
        )

    menu_items[:] = remaining_items


@hooks.register("insert_global_admin_css")
def section_menu_css():
    return format_html(
        '<link rel="stylesheet" href="{}">', static("css/admin-menu.css")
    )
