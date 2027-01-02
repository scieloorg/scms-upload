from django.core.management.base import BaseCommand
from django.template.defaultfilters import filesizeformat

from files_storage.models import AssetFile


class Command(BaseCommand):
    help = (
        "Apaga os PDFs e as imagens (AssetFile) que nenhum pacote usa. Sem "
        "--delete, só informa quantos seriam apagados. Pode ser interrompido e "
        "executado novamente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true", help="Apaga os arquivos")

    def handle(self, *args, **options):
        ids = list(AssetFile.select_unused().values_list("pk", flat=True))
        if not options["delete"]:
            self.stdout.write(f"Arquivos a apagar: {len(ids)}")
            return
        result = AssetFile.delete_unused(ids)
        self.stdout.write(
            f"Arquivos apagados: {result['total']} ({filesizeformat(result['size'])})"
        )
