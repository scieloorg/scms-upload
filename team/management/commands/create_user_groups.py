from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from team.permissions import filter_groups_with_team_scope, get_permissions_by_code
from team.policies.group_defaults import (
    get_instance_admin_permission_codes,
    get_team_group_defaults,
)


class Command(BaseCommand):
    help = "Initialize Django groups on a new Upload installation."

    @transaction.atomic
    def handle(self, **options):
        """
        Cria ou renomeia os grupos iniciais e atribui suas permissões padrão
        quando a instância ainda não possui grupos configurados.
        """
        permissions = get_permissions_by_code()
        defaults = get_team_group_defaults(permissions)
        groups = Group.objects.select_for_update().in_bulk(defaults, field_name="name")

        if filter_groups_with_team_scope(Group.objects.all()).exists():
            self.stdout.write("Groups already configured. No changes.")
            return

        self.configure_group(
            Group(),
            "Administradores",
            get_instance_admin_permission_codes(),
            permissions,
        )
        for key, (name, codes) in defaults.items():
            self.configure_group(groups.get(key) or Group(), name, codes, permissions)

    def configure_group(self, group, name, codes, permissions):
        """
        Atualiza o nome e adiciona as permissões informadas ao grupo.
        """
        missing = codes - permissions.keys()
        if missing:
            raise CommandError(f"Missing permissions: {sorted(missing)}")

        group.name = name
        group.save()
        group.permissions.add(*(permissions[key] for key in codes))

        self.stdout.write(name)
