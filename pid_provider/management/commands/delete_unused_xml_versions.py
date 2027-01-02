from django.core.management.base import BaseCommand
from django.template.defaultfilters import filesizeformat

from pid_provider.unused_xml_versions import MIN_DAYS, delete_unused_xml_versions


class Command(BaseCommand):
    help = (
        "Apaga as versões de XML (XMLVersion) que nenhum registro usa. Sem "
        "--delete, só informa quantas seriam apagadas. Pode ser interrompido e "
        "executado novamente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true", help="Apaga as versões")
        parser.add_argument(
            "--min-days",
            type=int,
            default=MIN_DAYS,
            help="Mantém as versões criadas nos últimos dias (padrão: %(default)s)",
        )

    def handle(self, *args, **options):
        result = delete_unused_xml_versions(
            min_days=options["min_days"], delete=options["delete"]
        )
        if options["delete"]:
            self.stdout.write(
                f"Versões apagadas: {result['total']} "
                f"({filesizeformat(result['size'])})"
            )
        else:
            self.stdout.write(f"Versões a apagar: {result['total']}")
