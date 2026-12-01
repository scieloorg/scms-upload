from contextlib import contextmanager
from functools import partial

from django.db import transaction
from wagtail.signal_handlers import disable_reference_index_auto_update
from wagtail.tasks import update_reference_index_task


@contextmanager
def defer_reference_index_update(instance):
    try:
        with disable_reference_index_auto_update():
            yield
    finally:
        # Reindex persisted partial results too; a rolled-back transaction discards the callback.
        transaction.on_commit(
            partial(
                update_reference_index_task.enqueue,
                instance._meta.app_label,
                instance._meta.model_name,
                str(instance.pk),
            ),
            using=instance._state.db,
        )
