from contextlib import contextmanager
from functools import partial

from django.db import connection, transaction
from wagtail.models import ReferenceIndex
from wagtail.signal_handlers import disable_reference_index_auto_update
from wagtail.tasks import update_reference_index_task

wagtail_create_or_update_for_object = ReferenceIndex.create_or_update_for_object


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


def lock_reference_index_of(instance):
    """
    Bloqueia, até o fim da transação, a indexação das referências de instance.

    É um bloqueio consultivo (advisory lock): não bloqueia registros, só outra
    indexação do mesmo objeto.
    """
    base_model = ([instance._meta.model] + instance._meta.get_parent_list())[-1]
    key = f"wagtail_reference_index:{base_model._meta.label_lower}:{instance.pk}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [key])


def create_or_update_for_object(instance):
    """
    Indexa as referências de instance, uma tarefa por vez para cada objeto.

    Salvar um item filho (ex.: JournalSection) indexa o objeto pai inteiro
    (Journal), e o Wagtail insere as referências sem ordem definida. Tarefas
    simultâneas do mesmo pai inseriam as mesmas referências em ordens
    diferentes e se bloqueavam mutuamente (deadlock).

    O bloqueio vem antes da leitura das referências: quem esperou encontra as
    que já foram gravadas e insere somente as que faltam.
    """
    lock_reference_index_of(instance)
    return wagtail_create_or_update_for_object(instance)


def serialize_reference_index_updates():
    """Faz o Wagtail usar create_or_update_for_object deste módulo."""
    ReferenceIndex.create_or_update_for_object = staticmethod(
        create_or_update_for_object
    )
