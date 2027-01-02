from django.core.management.base import BaseCommand
from django.template.defaultfilters import filesizeformat

from upload.models import PackageZip
from upload.submitted_files import delete_submitted_file


class Command(BaseCommand):
    help = (
        "Apaga os zips enviados cujo conteúdo já está nos documentos e mantém os "
        "registros. Execute antes separate_package_assets. Sem --delete, só "
        "informa quantos zips seriam verificados. Pode ser interrompido e "
        "executado novamente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true", help="Apaga os arquivos")

    def handle(self, *args, **options):
        ids = (
            PackageZip.objects.filter(packages__isnull=False)
            .exclude(file="")
            .order_by("pk")
            .values_list("pk", flat=True)
            .distinct()
        )
        if not options["delete"]:
            self.stdout.write(f"Zips a verificar: {ids.count()}")
            return
        total = size = kept = 0
        for pk in ids.iterator():
            deleted_size = delete_submitted_file(PackageZip.objects.get(pk=pk))
            if deleted_size is None:
                kept += 1
                continue
            total += 1
            size += deleted_size
        self.stdout.write(
            f"Zips apagados: {total} ({filesizeformat(size)}). Mantidos, por terem "
            f"conteúdo que não está nos documentos: {kept}"
        )
