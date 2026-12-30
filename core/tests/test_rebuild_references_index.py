from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command, get_commands
from django.db import connection
from django.test import TestCase, TransactionTestCase
from wagtail.management.commands.rebuild_references_index import (
    Command as WagtailCommand,
)
from wagtail.models import ReferenceIndex
from wagtail.signal_handlers import disable_reference_index_auto_update

from collection.models import Language
from core.utils.reference_index import iter_pks, wagtail_create_or_update_for_object
from journal.models import Journal, JournalSection

User = get_user_model()


class AdvisoryLockCounter:
    """Indexa o objeto e anota quantos bloqueios consultivos a conexão mantém."""

    def __init__(self):
        self.counts = []

    def __call__(self, instance):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks "
                "WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
            )
            self.counts.append(cursor.fetchone()[0])
        return wagtail_create_or_update_for_object(instance)


def create_journals(total):
    user = User.objects.create_user(username="rebuild")
    language = Language.objects.create(code2="pt", creator=user)
    journals = []
    for number in range(total):
        journal = Journal.objects.create(title=f"Journal {number}", creator=user)
        JournalSection.objects.create(
            parent=journal, language=language, text="Artigos", creator=user
        )
        journals.append(journal)
    return journals


def get_index():
    return set(
        ReferenceIndex.objects.values_list(
            "base_content_type",
            "content_type",
            "object_id",
            "to_content_type",
            "to_object_id",
            "content_path",
        )
    )


class RebuildReferencesIndexTest(TestCase):
    def setUp(self):
        with disable_reference_index_auto_update():
            self.journals = create_journals(3)

    def rebuild(self, **options):
        out = StringIO()
        call_command("rebuild_references_index", stdout=out, **options)
        return out.getvalue()

    def test_project_command_replaces_wagtail_command(self):
        self.assertEqual(get_commands()["rebuild_references_index"], "core")

    def test_rebuild_gives_the_same_index_as_wagtail(self):
        call_command(WagtailCommand(), stdout=StringIO())
        expected = get_index()
        ReferenceIndex.objects.all().delete()

        self.rebuild(chunk_size=2)

        self.assertTrue(expected)
        self.assertEqual(get_index(), expected)

    def test_rebuild_deletes_only_orphan_references(self):
        self.rebuild()
        expected = get_index()
        reference = ReferenceIndex.objects.filter(
            base_content_type=ContentType.objects.get_for_model(Journal)
        ).first()
        reference.pk = None
        reference.object_id = "999999"
        reference.save()

        output = self.rebuild()

        self.assertEqual(get_index(), expected)
        self.assertIn("deleted 1 orphan references", output)

    def test_hooks_are_loaded_before_selecting_models(self):
        with patch(
            "core.management.commands.rebuild_references_index.search_for_hooks",
            side_effect=RuntimeError("hooks"),
        ):
            with self.assertRaisesMessage(RuntimeError, "hooks"):
                self.rebuild()

    def test_iter_pks_reads_all_chunks(self):
        expected = [journal.pk for journal in self.journals]
        self.assertEqual(list(iter_pks(Journal, 2)), expected)


class RebuildReferencesIndexLocksTest(TransactionTestCase):
    def test_locks_do_not_accumulate(self):
        with disable_reference_index_auto_update():
            create_journals(3)
        counter = AdvisoryLockCounter()

        with patch(
            "core.utils.reference_index.wagtail_create_or_update_for_object", counter
        ):
            call_command("rebuild_references_index", stdout=StringIO())

        self.assertGreater(len(counter.counts), 1)
        self.assertEqual(set(counter.counts), {1})
