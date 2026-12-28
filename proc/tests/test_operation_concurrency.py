import threading
import time

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, transaction
from django.test import TransactionTestCase

from collection.models import Collection
from proc.models import IssueProc, IssueProcResult, Operation

User = get_user_model()


def exclude_events_in_other_connection(user, issue_proc, name, errors):
    close_old_connections()
    try:
        IssueProcResult.exclude_events(user, issue_proc, name)
    except Exception as e:
        errors.append(e)
    finally:
        connection.close()


def wait_for_blocked_session(timeout=10):
    """Aguarda outra conexão ficar à espera de um bloqueio."""
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
            if cursor.fetchone()[0]:
                return True
        time.sleep(0.05)
    return False


class OperationConcurrencyTest(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="operation")
        self.collection = Collection.objects.create(acron="psi", creator=self.user)
        self.issue_proc = self.create_issue_proc("1678-517720060002")

    def create_issue_proc(self, pid):
        return IssueProc.objects.create(
            collection=self.collection, pid=pid, creator=self.user
        )

    def test_start_excludes_events_since_last_execution(self):
        other_proc = self.create_issue_proc("1678-517720060003")
        kept = [
            IssueProcResult.create(self.user, self.issue_proc, "previous"),
            IssueProcResult.create(self.user, other_proc, "publish"),
        ]
        IssueProcResult.create(self.user, self.issue_proc, "publish")
        IssueProcResult.create(self.user, self.issue_proc, "later")

        started = self.issue_proc.start(self.user, "publish")

        expected = {item.pk for item in kept + [started]}
        self.assertEqual(
            set(IssueProcResult.objects.values_list("pk", flat=True)), expected
        )
        # não restam registros na tabela da classe base
        self.assertEqual(set(Operation.objects.values_list("pk", flat=True)), expected)

    def test_no_deadlock_when_event_is_finished_during_exclusion(self):
        """
        Operation.save grava em proc_operation e depois em
        proc_issueprocresult; a exclusão não pode bloqueá-las na ordem inversa.
        """
        event = IssueProcResult.create(self.user, self.issue_proc, "publish")
        errors = []
        thread = threading.Thread(
            target=exclude_events_in_other_connection,
            args=(self.user, self.issue_proc, "publish", errors),
        )
        try:
            with transaction.atomic():
                Operation.objects.filter(pk=event.pk).update(completed=True)
                thread.start()
                self.assertTrue(wait_for_blocked_session())
                IssueProcResult.objects.filter(pk=event.pk).update(sort_order=1)
        finally:
            thread.join(timeout=10)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertFalse(Operation.objects.filter(pk=event.pk).exists())

    def test_exclusion_waits_for_other_exclusion_of_the_same_proc(self):
        IssueProcResult.create(self.user, self.issue_proc, "publish")
        errors = []
        thread = threading.Thread(
            target=exclude_events_in_other_connection,
            args=(self.user, self.issue_proc, "publish", errors),
        )
        try:
            with transaction.atomic():
                IssueProcResult.exclude_events(self.user, self.issue_proc, "publish")
                thread.start()
                self.assertTrue(wait_for_blocked_session())
        finally:
            thread.join(timeout=10)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertFalse(IssueProcResult.objects.exists())
