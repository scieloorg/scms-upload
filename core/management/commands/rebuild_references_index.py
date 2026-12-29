"""
Substitui o comando de mesmo nome do Wagtail.

Entre comandos de mesmo nome, o Django usa o do app que aparece primeiro em
INSTALLED_APPS; core vem antes de wagtail.

O comando do Wagtail usa uma única transação e acumularia um bloqueio por
objeto (ver core.utils.reference_index), o que pode esgotar a memória de
bloqueios do PostgreSQL.
"""

from django.apps import apps
from django.core.management.base import BaseCommand
from wagtail.hooks import search_for_hooks
from wagtail.models import ReferenceIndex

from core.utils.reference_index import (
    delete_orphan_references,
    iter_pks,
    rebuild_references_of_object,
)

DEFAULT_CHUNK_SIZE = 1000


class Command(BaseCommand):
    help = (
        "Rebuilds the reference index, one object per transaction. "
        "It can run while tasks are running and can be safely run again "
        "if interrupted."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--chunk_size",
            type=int,
            default=DEFAULT_CHUNK_SIZE,
            help="Number of record ids to be fetched at once",
        )

    def handle(self, *args, chunk_size=DEFAULT_CHUNK_SIZE, verbosity=1, **options):
        # Os modelos registrados em wagtail_hooks (ex.: Journal) só passam a ser
        # indexados depois disso; sem eles, suas referências seriam apagadas.
        search_for_hooks()
        models = [
            model for model in apps.get_models() if ReferenceIndex.is_indexed(model)
        ]
        total = 0
        for number, model in enumerate(models, start=1):
            label = f"[{number}/{len(models)}] {model._meta.label}"
            count = self.rebuild_model(model, chunk_size, label, verbosity)
            total += count
            self.log(f"{label}: {count} indexed", verbosity)

        deleted = delete_orphan_references(models)
        self.log(
            f"Indexed {total} objects, deleted {deleted} orphan references", verbosity
        )

    def rebuild_model(self, model, chunk_size, label, verbosity):
        count = 0
        for pk in iter_pks(model, chunk_size):
            count += rebuild_references_of_object(model, pk)
            if count and count % chunk_size == 0:
                self.log(f"{label}: {count}...", verbosity)
        return count

    def log(self, message, verbosity):
        if verbosity:
            self.stdout.write(message)
            self.stdout.flush()
