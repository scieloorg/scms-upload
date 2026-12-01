import django_filters
from django.urls import include, path
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy
from wagtail import hooks
from wagtail.snippets.models import register_snippet
from django.contrib.auth import get_user_model
from django.shortcuts import redirect
from wagtail.permission_policies.base import BasePermissionPolicy
from django.urls import reverse
from wagtail.snippets.views.snippets import (
    CreateView as SnippetCreateView,
    EditView as SnippetEditView,
    IndexView as SnippetIndexView,
    InspectView as SnippetInspectView,
    SnippetViewSet,
    SnippetViewSetGroup,
)

from config.menu import get_menu_order
from core.users.permission_policies import (
    SuperuserOnlySnippetViewSetMixin,
    TeamScopedSnippetViewSetMixin,
)
from core.views import CommonControlFieldViewSet
from htmlxml.models import HTMLXML
from package.models import SPSPkg

from .models import ArticleProc, IssueProc, JournalProc, ProblemReport, ProcReport


class HTMLXMLFilterSet(django_filters.FilterSet):
    has_images = django_filters.BooleanFilter(
        field_name='html_img_total',
        lookup_expr='gt',
        label=_('Has Images'),
        method='filter_has_images',
    )

    has_tables = django_filters.BooleanFilter(
        field_name='html_table_total',
        lookup_expr='gt',
        label=_('Has Tables'),
        method='filter_has_tables',
    )

    has_attention_demands = django_filters.BooleanFilter(
        field_name='attention_demands',
        lookup_expr='gt',
        label=_('Has Attention Demands'),
        method='filter_has_attention_demands',
    )

    def filter_has_images(self, queryset, name, value):
        if value is True:
            return queryset.filter(html_img_total__gt=0)
        elif value is False:
            return queryset.filter(html_img_total=0)
        return queryset

    def filter_has_tables(self, queryset, name, value):
        if value is True:
            return queryset.filter(html_table_total__gt=0)
        elif value is False:
            return queryset.filter(html_table_total=0)
        return queryset

    def filter_has_attention_demands(self, queryset, name, value):
        if value is True:
            return queryset.filter(attention_demands__gt=0)
        elif value is False:
            return queryset.filter(attention_demands=0)
        return queryset

    class Meta:
        model = HTMLXML
        fields = [
            'html2xml_status',
            'quality',
            'pdf_langs',
            'html_translation_langs',
            'article_type',
            'empty_body',
            'has_images',
            'has_tables',
            'has_attention_demands',
        ]


class JournalProcViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = JournalProc
    collection_field = "collection"
    menu_label = _("Journal processes")
    menu_icon = "folder"
    menu_order = 200
    add_to_settings_menu = False

    list_display = [
        "journal",
        "pid",
        "availability_status",
        "migration_status",
        "qa_ws_status",
        "public_ws_status",
        "updated",
    ]
    list_filter = [
        "collection",
        "availability_status",
        "migration_status",
        "qa_ws_status",
        "public_ws_status",
    ]
    search_fields = [
        "acron",
        "pid",
        "journal__title",
        "journal__official_journal__issn_print",
        "journal__official_journal__issn_electronic",
    ]


class IssueProcViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = IssueProc
    collection_field = "collection"
    inspect_view_enabled = True
    menu_label = _("Issue processes")

    menu_icon = "folder"
    menu_order = 300
    add_to_settings_menu = False

    list_display = [
        "issue",
        "__str__",
        "docs_status",
        "files_status",
        "qa_ws_status",
        "public_ws_status",
        "updated",
    ]
    list_filter = [
        "collection",
        "migration_status",
        "docs_status",
        "files_status",
        "qa_ws_status",
        "public_ws_status",
        "issue__publication_year",
    ]
    search_fields = [
        "journal_proc__acron",
        "journal_proc__journal__title",
        "issue_folder",
        "issue__publication_year",
        "issue__volume",
        "issue__number",
        "issue__supplement",
        "pid",
    ]


class HTMLXMLViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = HTMLXML
    collection_field = "migrated_article__collection"
    menu_label = _("XML from HTML")
    menu_icon = "doc-full"
    menu_order = 300
    add_to_settings_menu = False
    inspect_view_enabled = True
    filterset_class = HTMLXMLFilterSet

    list_per_page = 10

    list_display = [
        "migrated_article",
        "html2xml_status",
        "quality",
        "attention_demands",
        "html_translation_langs",
        "pdf_langs",
        "n_paragraphs",
        "n_references",
        "created_updated",
    ]
    search_fields = [
        "migrated_article__pid",
        "html2xml_status",
        "article_type",
    ]


class SPSPkgFilterSet(django_filters.FilterSet):
    has_ppx = django_filters.BooleanFilter(
        field_name='ppx_id',
        lookup_expr='isnull',
        exclude=True,
        label=_('Has pid provider xml')
    )

    class Meta:
        model = SPSPkg
        fields = [
            'origin',
            'registered_in_core',
            'valid_texts',
            'valid_components',
            'is_public',
            'has_ppx',
        ]


class SPSPkgViewSet(SuperuserOnlySnippetViewSetMixin, CommonControlFieldViewSet):
    model = SPSPkg
    menu_label = _("SPS Package")
    inspect_view_enabled = True
    menu_icon = "doc-full"
    menu_order = 200
    add_to_settings_menu = False
    list_per_page = 10
    filterset_class = SPSPkgFilterSet  # <--- Filtro customizado associado

    list_display = [
        "sps_pkg_name",
        "pid_v3",
        "registered_in_core",
        "valid_texts",
        "valid_components",
        "is_public",
        "xml_uri",
        "created",
        "updated",
    ]

    # Obs: list_filter foi removido para evitar conflitos com o filterset_class
    search_fields = [
        "pid_v3",
        "sps_pkg_name",
    ]


class ArticleProcFilterSet(django_filters.FilterSet):
    has_sps_pkg = django_filters.BooleanFilter(
        field_name='sps_pkg_id',
        lookup_expr='isnull',
        exclude=True,
        label=_('Has SPS Package')
    )
    has_sps_pkg_article = django_filters.BooleanFilter(
        field_name='sps_pkg__article',
        lookup_expr='isnull',
        exclude=True,
        label=_('Has SPS Package Article')
    )

    class Meta:
        model = ArticleProc
        fields = [
            'collection',
            'pid_status',
            'migration_status',
            'xml_status',
            'sps_pkg_status',
            'qa_ws_status',
            'public_ws_status',
            'has_sps_pkg',
            'has_sps_pkg_article',
        ]


class ArticleProcViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = ArticleProc
    menu_label = _("Article processes")
    collection_field = "collection"
    inspect_view_enabled = True
    menu_icon = "doc-full"
    menu_order = 200
    add_to_settings_menu = False
    list_per_page = 10
    list_display = [
        "__str__",
        "collection",
        "xml_status",
        "sps_pkg_status",
        "migration_status",
        "qa_ws_status",
        "public_ws_status",
        "pid_status",
        "updated",
    ]
    filterset_class = ArticleProcFilterSet
    search_fields = [
        "sps_pkg__pid_v3",
        "pid",
        "sps_pkg__sps_pkg_name",
        "pkg_name",
        "issue_proc__issue_folder",
        "issue_proc__journal_proc__acron",
    ]


class ProcReportViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = ProcReport
    collection_field = "collection"
    menu_label = _("Processing Report")
    inspect_view_enabled = True
    menu_icon = "doc-full"
    menu_order = 200
    add_to_settings_menu = False

    list_per_page = 50

    list_display = [
        "pid",
        "collection",
        "task_name",
        "report_date",
        "updated",
        "created",
    ]
    list_filter = [
        "task_name",
        "collection",
        "item_type",
    ]
    search_fields = [
        "pid",
        "collection__name",
        "task_name",
        "report_date",
    ]


class SuperuserOnlyPermissionPolicy(BasePermissionPolicy):
    """
    Relatórios de problemas são exclusivos de administradores: só
    superusuários ativos veem o menu, a lista, o detalhe, o download e
    podem gerar ou apagar relatórios.
    """

    def user_has_permission(self, user, action):
        return bool(user.is_authenticated and user.is_active and user.is_superuser)

    def user_has_any_permission(self, user, actions):
        return self.user_has_permission(user, None)

    def users_with_any_permission(self, actions):
        return get_user_model().objects.filter(is_active=True, is_superuser=True)

    def users_with_permission(self, action):
        return self.users_with_any_permission([action])


class ProblemReportIndexView(SnippetIndexView):
    """
    O botão "Add" vira "Gerar relatório" (situação atual, sob demanda).
    Relatórios não são editáveis: o título leva à tela de detalhe (só
    leitura, com o download) e a ação "Editar" não aparece.
    """

    add_item_label = _("Generate report")

    def get_add_url(self):
        if self.user_has_permission("view"):
            return reverse("proc:generate_problem_report")

    def get_edit_url(self, instance):
        return None

    def get_queryset(self):
        # quem abre a lista vê como erro o que ficou "gerando" além do limite
        ProblemReport.mark_stale()
        return super().get_queryset()


class ProblemReportCreateView(SnippetCreateView):
    """Relatórios só são criados pela task; redireciona para o formulário."""

    def dispatch(self, request, *args, **kwargs):
        return redirect("proc:generate_problem_report")


class ProblemReportEditView(SnippetEditView):
    """Não há o que editar: redireciona para a tela de detalhe."""

    def dispatch(self, request, *args, **kwargs):
        return redirect("wagtailsnippets_proc_problemreport:inspect", kwargs["pk"])


class ProblemReportInspectView(SnippetInspectView):
    """Detalhe só leitura, sem o botão "Editar"."""

    def get_edit_url(self):
        return None


class ProblemReportViewSet(SnippetViewSet):
    model = ProblemReport

    @property
    def permission_policy(self):
        return SuperuserOnlyPermissionPolicy(self.model)

    index_view_class = ProblemReportIndexView
    add_view_class = ProblemReportCreateView
    edit_view_class = ProblemReportEditView
    inspect_view_class = ProblemReportInspectView
    menu_label = _("Migration problem reports")
    inspect_view_enabled = True
    menu_icon = "warning"
    menu_order = 200
    add_to_settings_menu = False
    list_per_page = 50
    list_display = [
        "scope_label",
        "status",
        "coverage",
        "total_items",
        "total_categories",
        "task_name",
        "download",
        "created",
        "expires_at",
    ]
    list_filter = ["status", "task_name", "item_types"]
    search_fields = ["scope_label", "task_name"]
    inspect_view_fields = [
        "download",
        "status",
        "notice",
        "coverage",
        "max_items",
        "language",
        "scope_label",
        "item_types",
        "total_items",
        "total_categories",
        "task_name",
        "created",
        "generated_at",
        "expires_at",
        "error",
    ]


class ProcessViewSetGroup(SnippetViewSetGroup):
    menu_label = pgettext_lazy("admin menu", "Processing")
    menu_name = "processing"
    menu_icon = "folder-open-inverse"
    menu_order = get_menu_order("processing")
    items = (
        JournalProcViewSet,
        IssueProcViewSet,
        ArticleProcViewSet,
        SPSPkgViewSet,
        HTMLXMLViewSet,
        ProcReportViewSet,
    )


# Registra o grupo de snippets
register_snippet(ProcessViewSetGroup)


@hooks.register("register_admin_urls")
def register_disclosure_url():
    return [
        path("proc/", include("proc.urls", namespace="proc")),
    ]
