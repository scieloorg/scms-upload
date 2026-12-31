import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command

from team.permissions import COLLECTION_SCOPE, get_permission_scope_codes


@pytest.mark.django_db
def test_group_setup_preserves_manual_changes(django_user_model):
    call_command("create_user_groups")
    group = Group.objects.get(name="Membros de coleção")
    user = django_user_model.objects.create_user(username="analyst")
    user.groups.add(group)
    group.name = "Equipe editorial"
    group.save()
    group.permissions.remove(group.permissions.get(codename="publish_package"))

    call_command("create_user_groups")

    assert user.groups.get().name == "Equipe editorial"
    assert get_permission_scope_codes(user, "upload.request_correction") == {
        COLLECTION_SCOPE
    }
    assert not user.has_perm("upload.publish_package")
