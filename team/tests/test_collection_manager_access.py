from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse

from collection.models import Collection
from journal.models import Journal, JournalCollection
from team.models import (
    CollectionTeamMember,
    Company,
    CompanyTeamMember,
    JournalCompanyContract,
    TeamRole,
)
from team.wagtail_hooks import CompanyTeamMemberViewSet


@pytest.mark.django_db
def test_collection_manager_only_sees_members_of_linked_companies(
    client, django_user_model, settings
):
    settings.ALLOWED_HOSTS = ["testserver"]
    manager = django_user_model.objects.create_user(username="collection-manager")
    person = django_user_model.objects.create_user(username="company-member")
    collection = Collection.objects.create(acron="own", name="Own", creator=manager)
    CollectionTeamMember.objects.create(
        user=manager, collection=collection, role=TeamRole.MANAGER, creator=manager
    )
    journal = Journal.objects.create(title="Journal", creator=manager)
    JournalCollection.objects.create(
        journal=journal, collection=collection, creator=manager
    )
    linked = Company.objects.create(name="Linked", creator=manager)
    outside = Company.objects.create(name="Outside", creator=manager)
    JournalCompanyContract.objects.create(
        journal=journal, company=linked, is_active=False, creator=manager
    )
    member = CompanyTeamMember.objects.create(
        company=linked, user=person, creator=manager
    )
    CompanyTeamMember.objects.create(company=outside, user=person, creator=manager)
    call_command("create_user_groups", sync_users=True, stdout=StringIO())

    client.force_login(manager)
    response = client.get(reverse("wagtailsnippets_team_companyteammember:list"))

    assert response.status_code == 200
    assert list(response.context["object_list"]) == [member]
    form = CompanyTeamMemberViewSet().get_form_class()(for_user=manager)
    assert list(form.fields["company"].queryset) == [linked]
