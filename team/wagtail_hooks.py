from copy import copy

from django.contrib.auth.models import Permission
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.actions.edit import EditAction
from wagtail.admin.menu import Menu, settings_menu
from wagtail.admin.panels import get_form_for_model
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import (
    EditView,
    SnippetViewSet,
    SnippetViewSetGroup,
)

from core.users.permission_policies import (
    TeamScopedSnippetViewSetMixin,
    TeamScopedViewBase,
)
from core.views import CommonControlFieldViewSet
from team.forms import JournalCompanyContractForm, MembershipForm
from team.models import (
    CollectionMembership,
    Company,
    CompanyMembership,
    JournalCompanyContract,
    JournalMembership,
)
from team.permissions import CHANGE_GROUP_PERMISSION
from team.policies.company import scope_companies
from team.policies.contract import scope_contracts
from team.policies.membership import scope_memberships

ACTIVATE_MEMBERSHIP_ACTION = "team.activate_membership"
DEACTIVATE_MEMBERSHIP_ACTION = "team.deactivate_membership"
ACCOUNT_MENU_ITEMS = ("groups", "users")
ADMIN_PERMISSION_APPS = (
    "team",
    "upload",
    "journal",
    "collection",
    "article",
    "issue",
    "files_storage",
    "pid_provider",
    "migration",
    "proc",
    "django_celery_beat",
    "tracker",
    "package",
    "htmlxml",
    "publication",
)


@hooks.register("register_permissions")
def register_upload_permissions():
    """
    Disponibiliza na tela de grupos do Wagtail apenas as permissões dos apps
    gerenciáveis pela aplicação.
    """
    return Permission.objects.filter(content_type__app_label__in=ADMIN_PERMISSION_APPS)


@hooks.register("register_log_actions")
def register_membership_actions(actions):
    """
    Registra ações de auditoria específicas para ativação e desativação de
    vínculos de equipe.
    """
    actions.register_action(
        ACTIVATE_MEMBERSHIP_ACTION,
        _("Activate membership"),
        _("Membership activated"),
    )
    actions.register_action(
        DEACTIVATE_MEMBERSHIP_ACTION,
        _("Deactivate membership"),
        _("Membership deactivated"),
    )


class MembershipEditAction(EditAction):
    """
    Ajusta a ação registrada no log quando o vínculo é ativado ou desativado.
    """

    def execute(self, **kwargs):
        if self.form and "is_active" in self.form.changed_data:
            self.log_action = (
                ACTIVATE_MEMBERSHIP_ACTION
                if self.instance.is_active
                else DEACTIVATE_MEMBERSHIP_ACTION
            )

        return super().execute(**kwargs)


class MembershipEditView(TeamScopedViewBase, EditView):
    action_class = MembershipEditAction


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
    edit_view_class = MembershipEditView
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
    scope_policy = staticmethod(scope_companies)
    inspect_view_enabled = True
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
    scope_policy = staticmethod(scope_contracts)
    inspect_view_enabled = True
    menu_label = _("Journal-Company Contracts")
    menu_icon = "doc-full"
    add_to_settings_menu = False
    exclude_from_explorer = False
    base_form_class = JournalCompanyContractForm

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


class TeamAccessMenu(Menu):
    def menu_items_for_request(self, request):
        items = super().menu_items_for_request(request)
        if request.user.has_perm(CHANGE_GROUP_PERMISSION):
            return items

        return [item for item in items if item.name not in ACCOUNT_MENU_ITEMS]


@hooks.register("construct_settings_menu")
def remove_account_settings_items(_request, items):
    items[:] = [item for item in items if item.name not in ACCOUNT_MENU_ITEMS]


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

    def get_menu_item(self, order=None):
        item = super().get_menu_item(order=order)
        registered_links = {
            link.name: link
            for link in settings_menu.registered_menu_items
            if link.name in ACCOUNT_MENU_ITEMS
        }
        account_items = []
        for order, name in enumerate(
            ACCOUNT_MENU_ITEMS, start=-len(ACCOUNT_MENU_ITEMS)
        ):
            link = copy(registered_links[name])
            link.order = order
            account_items.append(link)
        item.menu = TeamAccessMenu(
            items=[*account_items, *item.menu.initial_menu_items]
        )

        return item


register_snippet(TeamViewSetGroup)
