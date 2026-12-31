from urllib.parse import urlencode

from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSetGroup

from core.users.permission_policies import (
    SuperuserOnlySnippetViewSetMixin,
    TeamScopedDeleteView,
    TeamScopedSnippetViewSetMixin,
)
from core.views import CommonControlFieldViewSet
from pid_provider.bulk_actions.eliminate import EliminateBulkAction
from pid_provider.filtersets import PidProviderXMLFilterSet
from pid_provider.models import (
    FixPidV2,
    OtherPid,
    PidProviderConfig,
    PidProviderXML,
    PidProviderXMLRegistration,
    XMLVersion,
)
from pid_provider.views import PidProviderXMLIndexView


class PidProviderXMLDeleteView(TeamScopedDeleteView):
    """
    Leva à confirmação da eliminação em lote, com um só registro: a exclusão
    padrão manteria o artigo e o pacote, sem o registro, e o artigo no site.
    """

    def dispatch(self, request, *args, **kwargs):
        url = reverse(
            "wagtail_bulk_action",
            args=["pid_provider", "pidproviderxml", EliminateBulkAction.action_type],
        )
        params = {"id": self.object.pk, "next": reverse(self.index_url_name)}
        return redirect(f"{url}?{urlencode(params)}")


class PidProviderXMLViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = PidProviderXML
    collection_field = "collections"
    menu_label = _("PID records")
    menu_icon = "folder"
    add_to_settings_menu = False
    # tamanho do lote que pode ser selecionado para a eliminação
    list_per_page = 50
    index_view_class = PidProviderXMLIndexView
    delete_view_class = PidProviderXMLDeleteView
    filterset_class = PidProviderXMLFilterSet

    # Configuração de listagem
    list_display = [
        "pkg_name",
        "collection_list",
        "v3",
        "v2",
        "aop_pid",
        "proc_status",
        "other_pid_count",
        "updated",
    ]
    search_fields = (
        "pkg_name",
        "v3",
        "v2",
        "aop_pid",
        "main_doi",
        "pub_year",
        "available_since",
    )

    # Configuração de export
    list_export = [
        "pkg_name",
        "proc_status",
        "v3",
        "v2",
        "aop_pid",
        "main_doi",
        "pub_year",
        "available_since",
        "other_pid_count",
        "registered_in_core",
    ]
    export_filename = "pid_provider_xmls"

    def get_queryset(self, request):
        # coluna collection_list: evita uma consulta por linha
        return super().get_queryset(request).prefetch_related("collections")


class OtherPidViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = OtherPid
    collection_field = "pid_provider_xml__collections"
    menu_label = _("Alternative PIDs")
    menu_icon = "folder"
    add_to_settings_menu = False
    list_per_page = 10

    # Configuração de listagem
    list_display = [
        "pid_provider_xml",
        "pid_in_xml",
        "pid_type",
        "created",
        "updated",
    ]
    list_filter = {
        "pid_type": ["exact"],
    }
    search_fields = ("pid_in_xml", "pid_provider_xml__v3", "pid_provider_xml__pkg_name")

    # Configuração de export
    list_export = [
        "pid_provider_xml",
        "pid_in_xml",
        "pid_type",
        "created",
        "updated",
    ]
    export_filename = "other_pids"


class PidProviderConfigViewSet(
    SuperuserOnlySnippetViewSetMixin,
    CommonControlFieldViewSet,
):
    model = PidProviderConfig
    menu_label = _("PID provider settings")
    menu_icon = "folder"
    list_per_page = 10

    # Configuração de listagem
    list_display = [
        "pid_provider_api_post_xml",
        "pid_provider_api_get_token",
    ]

    # Configuração de export
    list_export = [
        "pid_provider_api_post_xml",
        "pid_provider_api_get_token",
    ]
    export_filename = "pid_provider_config"


class FixPidV2ViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = FixPidV2
    collection_field = "pid_provider_xml__collections"
    menu_label = _("PID v2 corrections")
    menu_icon = "folder"
    add_to_settings_menu = False
    list_per_page = 10

    # Configuração de listagem
    list_display = [
        "pid_provider_xml",
        "correct_pid_v2",
        "fixed_in_core",
        "fixed_in_upload",
        "created",
        "updated",
    ]
    list_filter = {
        "fixed_in_core": ["exact"],
        "fixed_in_upload": ["exact"],
    }
    search_fields = (
        "correct_pid_v2",
        "pid_provider_xml__v3",
        "pid_provider_xml__pkg_name",
    )

    # Configuração de export
    list_export = [
        "pid_provider_xml",
        "correct_pid_v2",
        "fixed_in_core",
        "fixed_in_upload",
        "created",
        "updated",
    ]
    export_filename = "fix_pid_v2"


class XMLVersionViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = XMLVersion
    collection_field = "pid_provider_xml__collections"
    menu_label = _("XML Versions")
    menu_icon = "folder"
    add_to_settings_menu = False
    list_per_page = 10

    # Configuração de listagem
    list_display = [
        "pid_provider_xml",
        "file",
        "finger_print",
        "updated",
    ]
    search_fields = (
        "file__path",
        "pid_provider_xml__v3",
        "pid_provider_xml__v2",
        "pid_provider_xml__aop_pid",
        "pid_provider_xml__pkg_name",
        "pub_year",
        "available_since",
    )


class PidProviderXMLRegistrationViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = PidProviderXMLRegistration
    collection_field = "pid_provider_xml__collections"
    icon = "doc-empty-inverse"
    menu_label = _("PID registration history")
    menu_name = "pid_provider_xml_registration"

    # ordenação na listagem
    ordering = ["-created"]

    # colunas da listagem
    list_display = (
        "pkg_name",
        "event_status",
        "pid_provider_xml",
        "created",
    )

    # filtros laterais
    list_filter = ("event_status", "created")

    # busca
    search_fields = ("pkg_name", "pid_provider_xml__v2", "pid_provider_xml__v3")

    # paginação (tabela cresce em volume)
    list_per_page = 50

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if queryset is None:
            queryset = self.model._default_manager.all()
        return queryset.select_related("pid_provider_xml")


# Grupo de ViewSets
class PidProviderViewSetGroup(SnippetViewSetGroup):
    menu_label = _("Pid Provider")
    menu_name = "pid-provider"
    menu_icon = "folder-open-inverse"
    items = (
        PidProviderXMLViewSet,
        OtherPidViewSet,
        XMLVersionViewSet,
        FixPidV2ViewSet,
        PidProviderXMLRegistrationViewSet,
        PidProviderConfigViewSet,
    )


# Registrar o grupo de snippets
register_snippet(PidProviderViewSetGroup)
# order=1: depois da exclusão em lote padrão do Wagtail, para substituí-la
hooks.register("register_bulk_action", EliminateBulkAction, order=1)
