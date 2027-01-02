import logging

from django.core.management.base import BaseCommand
from django.template.defaultfilters import filesizeformat


class SeparateAssetsCommand(BaseCommand):
    """
    Base dos comandos que convertem os registros que ainda têm o zip completo
    (ver files_storage.zip_assets.ZipAssetsMixin). Subclasses definem model.
    """

    model = None
    help = (
        "Separa os PDFs e as imagens dos pacotes que ainda têm o zip completo, "
        "para que cada conteúdo seja gravado uma única vez. Sem --apply, só "
        "informa quantos pacotes seriam verificados. Pode ser interrompido e "
        "executado novamente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Converte os pacotes")
        parser.add_argument("--limit", type=int, help="Máximo de pacotes a converter")

    def handle(self, *args, **options):
        ids = (
            self.model.objects.filter(asset_items__isnull=True)
            .exclude(file="")
            .exclude(file__isnull=True)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if not options["apply"]:
            self.stdout.write(f"Pacotes a verificar: {ids.count()}")
            return

        total = failures = before = after = 0
        for pk in ids.iterator():
            try:
                item = self.model.objects.get(pk=pk)
                size = item.file.size
                if not item.separate_assets():
                    continue
                before += size
                after += item.file.size
            except Exception as e:
                logging.exception(e)
                failures += 1
                continue
            total += 1
            if total % 100 == 0:
                self.stdout.write(f"{total} pacotes convertidos (último id: {pk})")
            if options["limit"] and total >= options["limit"]:
                break
        self.stdout.write(
            f"Pacotes convertidos: {total}. Zips: de {filesizeformat(before)} para "
            f"{filesizeformat(after)}, sem contar os PDFs e imagens, gravados uma "
            "única vez em assets/"
        )
        if failures:
            self.stdout.write(f"Pacotes com erro, mantidos como estavam: {failures}")
