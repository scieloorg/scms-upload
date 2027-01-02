import logging
import os

from django.conf import settings
from django.core.management.base import BaseCommand

from upload.package_files import find_preview_folders, move_preview_folder


class Command(BaseCommand):
    help = (
        "Grava uma única vez os arquivos das pastas .optz, da pré-visualização, e "
        "apaga as pastas. As que não são de nenhum pacote são só apagadas. Sem "
        "--move, só informa quantas são. Pode ser interrompido e executado "
        "novamente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--move", action="store_true", help="Move os arquivos")

    def handle(self, *args, **options):
        media = settings.MEDIA_ROOT
        folders = list(find_preview_folders(os.path.join(media, "upload")))
        if not options["move"]:
            self.stdout.write(f"Pastas a mover: {len(folders)}")
            return
        moved = without_package = failures = 0
        for folder in folders:
            try:
                if move_preview_folder(folder, media):
                    moved += 1
                else:
                    without_package += 1
            except Exception as e:
                logging.exception(e)
                failures += 1
        self.stdout.write(
            f"Pastas movidas: {moved}. Apagadas, sem pacote: {without_package}. "
            f"Com erro, mantidas: {failures}"
        )
