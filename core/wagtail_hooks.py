from django.templatetags.static import static
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.admin.navigation import get_site_for_user
from wagtail.admin.site_summary import SummaryItem
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSetGroup

from article.models import Article
from article.wagtail_hooks import ArticleSnippetViewSet, ArticleWebPageSnippetViewSet
from collection.models import Collection
from collection.wagtail_hooks import CollectionViewSet, WebSiteConfigurationViewSet
from config.menu import WAGTAIL_MENU_APPS_ORDER, get_menu_order
from files_storage.wagtail_hooks import MinioConfigurationViewSet
from issue.wagtail_hooks import IssueSnippetViewSet, TOCSnippetViewSet
from journal.models import Journal
from journal.wagtail_hooks import JournalCollectionViewSet, JournalViewSet
from team.authorization import get_user_accessible_apps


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
    items = (WebSiteConfigurationViewSet, MinioConfigurationViewSet)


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
def reorder_menu_items(request, menu_items):
    for item in menu_items:
        if item.label in WAGTAIL_MENU_APPS_ORDER:
            item.order = get_menu_order(item.label)


@hooks.register("construct_main_menu")
def remove_menu_items(request, menu_items):
    user = request.user

    if not user.is_superuser:
        menu_items[:] = [
            item
            for item in menu_items
            if item.name not in ["documents", "explorer", "reports"]
        ]

    accessible_apps = get_user_accessible_apps(user)
    menu_to_app_mapping = {
        "upload": "upload",
        "team": "team",
        "institutions": "institution",
        "locations": "location",
        "migration": "migration",
        "doi": "doi",
        "pid-provider": "pid_provider",
        "publication": "publication",
        "package": "package",
        "processes": "proc",
        "tracker": "tracker",
        "files-storage": "files_storage",
        "htmlxml": "htmlxml",
        "researcher": "researcher",
        "core-settings": "core_settings",
        "django-celery-beat": "django_celery_beat",
    }

    menu_items[:] = [
        item
        for item in menu_items
        if item.name not in menu_to_app_mapping
        or menu_to_app_mapping[item.name] in accessible_apps
        or user.is_superuser
    ]


@hooks.register("insert_global_admin_css")
def section_menu_css():
    return format_html(
        '<link rel="stylesheet" href="{}">', static("css/admin-menu.css")
    )
