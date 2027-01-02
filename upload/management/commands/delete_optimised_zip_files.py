import os

from django.conf import settings
from django.core.management.base import BaseCommand
from django.template.defaultfilters import filesizeformat

from upload.optimised_packages import delete_optimised_zip_files


class Command(BaseCommand):
    help = (
        "Lista ou apaga os .optz.zip antigos, que repetem o conteúdo da pasta "
        "usada na pré-visualização. Sem --delete, só informa o que seria apagado."
    )

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true", help="Apaga os arquivos")

    def handle(self, *args, **options):
        result = delete_optimised_zip_files(
            os.path.join(settings.MEDIA_ROOT, "upload"), delete=options["delete"]
        )
        action = "apagados" if options["delete"] else "a apagar"
        self.stdout.write(
            f"Arquivos {action}: {result['total']} ({filesizeformat(result['size'])})"
        )
