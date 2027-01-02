import logging

from django.core.management.base import BaseCommand, CommandError
from django.template.defaultfilters import filesizeformat

from files_storage.private_media import PrivateStorageError
from migration.models import MigratedFile


class Command(BaseCommand):
    help = (
        "Leva para o bucket privado os arquivos migrados que estão em disco. Sem "
        "--move, só informa quantos são. Pode ser interrompido e executado "
        "novamente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--move", action="store_true", help="Leva os arquivos")

    def handle(self, *args, **options):
        storage = MigratedFile.file.field.storage
        try:
            if not storage.get_minio():
                raise CommandError(
                    "Cadastre o bucket privado em MinIO storage, com o nome "
                    f'"{storage.config_name}".'
                )
        except PrivateStorageError as e:
            raise CommandError(str(e))

        total = size = failures = 0
        names = (
            MigratedFile.objects.exclude(file="")
            .exclude(file__isnull=True)
            .order_by("pk")
            .values_list("file", flat=True)
        )
        for name in names.iterator():
            if not storage.exists_on_disk(name):
                continue
            if options["move"]:
                try:
                    size += storage.move_to_bucket(name)
                except PrivateStorageError as e:
                    raise CommandError(str(e))
                except Exception as e:
                    logging.exception(e)
                    failures += 1
                    continue
            else:
                size += storage.size(name)
            total += 1

        action = "levados" if options["move"] else "a levar"
        self.stdout.write(f"Arquivos {action}: {total} ({filesizeformat(size)})")
        if failures:
            self.stdout.write(f"Arquivos com erro, mantidos em disco: {failures}")
