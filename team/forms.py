from wagtail.admin.forms import WagtailAdminModelForm

from team.permissions import has_global_team_management_permission
from team.policies.company import get_selectable_companies
from team.policies.membership import (
    get_membership_institution_ids,
    get_membership_user_choices,
)
from team.policies.scopes import get_team_management_scope_ids


class MembershipForm(WagtailAdminModelForm):
    """
    Aplica as opções autorizadas pela policy de vínculos de equipe.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if has_global_team_management_permission(self.for_user):
            return

        institution = self.instance.institution_field
        action = "change" if self.instance.pk else "add"
        scope = get_team_management_scope_ids(self.for_user, self._meta.model, action)

        institution_field = self.fields[institution]
        institution_ids = get_membership_institution_ids(scope, institution)
        institution_field.queryset = institution_field.queryset.filter(
            pk__in=institution_ids
        )

        user_field = self.fields["user"]
        user_field.queryset = get_membership_user_choices(
            self.for_user, user_field.queryset
        )


class JournalCompanyContractForm(WagtailAdminModelForm):
    """
    Aplica as opções autorizadas pela policy de contratos.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if has_global_team_management_permission(self.for_user):
            return

        action = "change" if self.instance.pk else "add"
        scope = get_team_management_scope_ids(self.for_user, self._meta.model, action)

        journal = self.fields["journal"]
        journal.queryset = journal.queryset.filter(pk__in=scope["journal_list_ids"])

        company = self.fields["company"]
        company.queryset = get_selectable_companies(self.for_user, company.queryset)
