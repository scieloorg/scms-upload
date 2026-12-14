from django.db.models import Q
from wagtail.admin.forms import WagtailAdminModelForm

from team.models import (
    CollectionTeamMember,
    CompanyTeamMember,
    JournalTeamMember,
    TeamRole,
)
from team.policies import collection_managed_company_ids, collection_managed_journal_ids


class ManagedRelationAdminForm(WagtailAdminModelForm):
    membership_model = None
    relation_field = None
    collection_scope_ids = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.for_user and not self.for_user.is_superuser:
            relation_ids = self.membership_model.objects.filter(
                user=self.for_user,
                role=TeamRole.MANAGER,
                is_active_member=True,
                **{f"{self.relation_field}__isnull": False},
            ).values_list(self.relation_field, flat=True)
            field = self.fields[self.relation_field]
            scope = Q(pk__in=relation_ids)
            if self.collection_scope_ids:
                scope |= Q(pk__in=self.collection_scope_ids(self.for_user))
            field.queryset = field.queryset.filter(scope)


class CollectionTeamMemberAdminForm(ManagedRelationAdminForm):
    membership_model = CollectionTeamMember
    relation_field = "collection"


class JournalTeamMemberAdminForm(ManagedRelationAdminForm):
    membership_model = JournalTeamMember
    relation_field = "journal"
    collection_scope_ids = staticmethod(collection_managed_journal_ids)


class CompanyTeamMemberAdminForm(ManagedRelationAdminForm):
    membership_model = CompanyTeamMember
    relation_field = "company"
    collection_scope_ids = staticmethod(collection_managed_company_ids)


class JournalCompanyContractAdminForm(ManagedRelationAdminForm):
    membership_model = JournalTeamMember
    relation_field = "journal"
    collection_scope_ids = staticmethod(collection_managed_journal_ids)
