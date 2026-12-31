from django import forms
from django.utils.translation import gettext_lazy as _
from django_filters import MultipleChoiceFilter
from wagtail.admin.filters import WagtailFilterSet

from core.users.permission_policies import TeamScopedSnippetViewSetMixin
from core.views import CommonControlFieldViewSet

from . import choices
from .models import Collection, WebSiteConfiguration


class CollectionFilterSet(WagtailFilterSet):
    # django-filter não gera filtro automaticamente para ArrayField
    # (ChoiceArrayField), por isso network_classification é declarado aqui
    network_classification = MultipleChoiceFilter(
        choices=choices.NETWORK_CLASSIFICATION,
        method="filter_network_classification",
        label=_("Network classification"),
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = Collection
        fields = ["acron", "platform_status"]

    def filter_network_classification(self, queryset, name, value):
        if not value:
            return queryset
        # coleções que tenham ao menos uma das classificações selecionadas
        return queryset.filter(**{f"{name}__overlap": list(value)})


class CollectionViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = Collection
    inspect_view_enabled = True
    collection_field = "id"
    menu_label = _("Collections")
    menu_icon = "doc-full"
    add_to_settings_menu = False

    list_display = (
        "acron",
        "name",
        "platform_status",
        "network_classification",
        "created",
        "updated",
        "updated_by",
    )
    filterset_class = CollectionFilterSet
    search_fields = (
        "name",
        "acron",
    )


class WebSiteConfigurationViewSet(
    TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet
):
    model = WebSiteConfiguration
    inspect_view_enabled = True
    inspect_view_fields = ("collection", "url", "purpose", "enabled")
    collection_field = "collection"
    menu_label = _("QA and public sites")
    menu_icon = "doc-full"

    list_display = (
        "collection",
        "url",
        "purpose",
        "enabled",
        "created",
        "updated",
        "updated_by",
    )
    list_filter = (
        "purpose",
        "enabled",
    )
    search_fields = ("url", "collection__acron", "collection__name")
