from django.core.management.base import BaseCommand
from django.template.defaultfilters import filesizeformat

from proc.models import ArticleProc
from proc.processed_xml import (
    can_delete_processed_xml_file,
    delete_processed_xml_file,
    select_items_to_delete,
)


class Command(BaseCommand):
    help = (
        "Apaga os arquivos de ArticleProc.processed_xml cujo XML já está "
        "registrado. Sem --delete, só informa quantos seriam apagados. Pode ser "
        "interrompido e executado novamente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true", help="Apaga os arquivos")

    def handle(self, *args, **options):
        total = size = 0
        for item in select_items_to_delete(ArticleProc).iterator(chunk_size=500):
            if not options["delete"]:
                total += int(can_delete_processed_xml_file(item))
                continue
            size += delete_processed_xml_file(item)
            total += int(not item.processed_xml)
        if options["delete"]:
            self.stdout.write(f"Arquivos apagados: {total} ({filesizeformat(size)})")
        else:
            self.stdout.write(f"Arquivos a apagar: {total}")
