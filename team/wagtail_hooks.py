from django.utils.translation import gettext_lazy as _
from wagtail.admin.panels import get_form_for_model
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from core.users.permission_policies import TeamScopedSnippetViewSetMixin
from core.views import CommonControlFieldViewSet
from team.forms import JournalCompanyContractAdminForm, MembershipForm
from team.models import (
    CollectionMembership,
    Company,
    CompanyMembership,
    JournalCompanyContract,
    JournalMembership,
)
from team.policies import CompanyPolicy, JournalCompanyContractPolicy
from team.policies.membership import scope_memberships


class TeamAdminFormViewSetMixin:
    """
    Constrói o formulário do snippet aplicando `base_form_class` sobre os
    painéis definidos no modelo.
    """

    def get_form_class(self, for_update=False):
        if not self._edit_handler:
            return super().get_form_class(for_update=for_update)

        return get_form_for_model(
            self.model,
            form_class=self.base_form_class,
            **self._edit_handler.get_form_options(),
        )


class MembershipViewSet(
    TeamScopedSnippetViewSetMixin, TeamAdminFormViewSetMixin, SnippetViewSet
):
    copy_view_enabled = False
    base_form_class = MembershipForm
    scope_policy = staticmethod(scope_memberships)
    inspect_view_enabled = True
    menu_icon = "group"
    list_display = ("user", "is_active")


class CollectionMembershipViewSet(MembershipViewSet):
    model = CollectionMembership
    menu_label = _("Collection Team Members")
    list_display = ("user", "collection", "is_active")
    list_filter = ("is_active", "collection")
    search_fields = (
        "collection__name",
        "collection__acron",
        "user__name",
        "user__username",
        "user__email",
    )


class CompanyViewSet(TeamScopedSnippetViewSetMixin, CommonControlFieldViewSet):
    model = Company
    scope_policy = CompanyPolicy
    menu_label = _("Companies")
    menu_icon = "group"
    add_to_settings_menu = False
    exclude_from_explorer = False

    list_display = (
        "name",
        "personal_contact",
        "contact_email",
        "certified_since",
        "is_active",
        "updated",
    )
    list_filter = ("is_active", "certified_since")
    search_fields = (
        "name",
        "personal_contact",
        "contact_email",
        "url",
    )


class JournalMembershipViewSet(MembershipViewSet):
    model = JournalMembership
    menu_label = _("Journal Team Members")
    list_display = ("user", "journal", "is_active")
    list_filter = ("is_active", "journal")
    search_fields = (
        "user__username",
        "user__email",
        "user__name",
        "journal__title",
    )


class CompanyMembershipViewSet(MembershipViewSet):
    model = CompanyMembership
    menu_label = _("Company Team Members")
    list_display = ("user", "company", "is_active")
    list_filter = ("is_active", "company")
    search_fields = (
        "user__username",
        "user__email",
        "user__name",
        "company__name",
    )


class JournalCompanyContractViewSet(
    TeamScopedSnippetViewSetMixin,
    TeamAdminFormViewSetMixin,
    CommonControlFieldViewSet,
):
    model = JournalCompanyContract
    scope_policy = JournalCompanyContractPolicy
    menu_label = _("Journal-Company Contracts")
    menu_icon = "doc-full"
    add_to_settings_menu = False
    exclude_from_explorer = False
    base_form_class = JournalCompanyContractAdminForm

    list_display = (
        "journal",
        "company",
        "is_active",
        "start_date",
        "end_date",
    )
    list_filter = ("is_active", "start_date", "end_date")
    search_fields = (
        "journal__title",
        "company__name",
    )


class TeamViewSetGroup(SnippetViewSetGroup):
    items = [
        CollectionMembershipViewSet,
        JournalMembershipViewSet,
        CompanyViewSet,
        CompanyMembershipViewSet,
        JournalCompanyContractViewSet,
    ]
    menu_icon = "group"
    menu_label = _("Teams and access")
    menu_name = "teams"


register_snippet(TeamViewSetGroup)
