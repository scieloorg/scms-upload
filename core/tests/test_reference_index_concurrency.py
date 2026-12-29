import threading
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import TransactionTestCase
from wagtail.models import ReferenceIndex
from wagtail.signal_handlers import disable_reference_index_auto_update
from wagtail.tasks import update_reference_index_task

from collection.models import Language
from journal.models import Journal, JournalSection

User = get_user_model()


class OppositeOrderBulkCreate:
    """
    Simula a ordem indefinida das inserções: cada thread insere as referências
    na ordem inversa da outra e, após a primeira, espera a outra thread.
    """

    def __init__(self):
        self.bulk_create = ReferenceIndex.objects.bulk_create
        self.barrier = threading.Barrier(2, timeout=2)

    def __call__(self, items, **kwargs):
        reverse = threading.current_thread().name == "reverse"
        items = sorted(items, key=lambda item: item.content_path, reverse=reverse)
        self.bulk_create(items[:1], **kwargs)
        try:
            self.barrier.wait()
        except threading.BrokenBarrierError:
            # a outra thread não chegou aqui: espera a sua vez
            pass
        self.bulk_create(items[1:], **kwargs)


def update_reference_index(section, errors):
    close_old_connections()
    try:
        update_reference_index_task.call("journal", "journalsection", str(section.pk))
    except Exception as e:
        errors.append(e)
    finally:
        connection.close()


class ReferenceIndexConcurrencyTest(TransactionTestCase):
    def setUp(self):
        user = User.objects.create_user(username="reference")
        language = Language.objects.create(code2="pt", creator=user)
        with disable_reference_index_auto_update():
            self.journal = Journal.objects.create(title="Journal", creator=user)
            self.sections = [
                JournalSection.objects.create(
                    parent=self.journal,
                    language=language,
                    code=code,
                    text=code,
                    creator=user,
                )
                for code in ("A", "B")
            ]

    def test_no_deadlock_when_sections_of_the_same_journal_are_indexed(self):
        errors = []
        threads = [
            threading.Thread(
                target=update_reference_index, name=name, args=(section, errors)
            )
            for name, section in zip(("direct", "reverse"), self.sections)
        ]
        with patch.object(
            ReferenceIndex.objects, "bulk_create", OppositeOrderBulkCreate()
        ):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        indexed = set(
            ReferenceIndex.get_references_for_object(self.journal).values_list(
                "content_path", flat=True
            )
        )
        for section in self.sections:
            self.assertIn(f"j_sections.{section.pk}.language", indexed)
