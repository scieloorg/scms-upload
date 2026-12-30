from contextlib import contextmanager
from functools import partial

from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.db.models import CharField, Exists, OuterRef
from django.db.models.functions import Cast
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


def get_base_model(model):
    """Modelo mais genérico, com o qual o Wagtail identifica o objeto no índice."""
    return ([model] + model._meta.get_parent_list())[-1]


def lock_reference_index(model, pk):
    """
    Bloqueia, até o fim da transação, a indexação das referências de um objeto.

    É um bloqueio consultivo (advisory lock): não bloqueia registros, só outra
    indexação do mesmo objeto.
    """
    key = f"wagtail_reference_index:{get_base_model(model)._meta.label_lower}:{pk}"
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
    lock_reference_index(instance._meta.model, instance.pk)
    return wagtail_create_or_update_for_object(instance)


def serialize_reference_index_updates():
    """Faz o Wagtail usar create_or_update_for_object deste módulo."""
    ReferenceIndex.create_or_update_for_object = staticmethod(
        create_or_update_for_object
    )


@transaction.atomic
def rebuild_references_of_object(model, pk):
    """
    Atualiza as referências de um objeto em uma transação própria.

    O objeto é lido depois do bloqueio, para não gravar dados que outra tarefa
    acabou de mudar. Retorna False se ele foi apagado nesse meio-tempo.
    """
    lock_reference_index(model, pk)
    instance = model._default_manager.filter(pk=pk).first()
    if instance is None:
        return False
    ReferenceIndex.create_or_update_for_object(instance)
    return True


def iter_pks(model, chunk_size):
    """Percorre os ids em lotes, sem manter transação nem cursor abertos."""
    items = model._default_manager.order_by("pk").values_list("pk", flat=True)
    pks = list(items[:chunk_size])
    while pks:
        yield from pks
        pks = list(items.filter(pk__gt=pks[-1])[:chunk_size])


def delete_orphan_references(models):
    """
    Apaga as referências cujo objeto de origem não existe mais ou cujo modelo
    deixou de ser indexado. Retorna a quantidade apagada.
    """
    base_models = {get_base_model(model) for model in models}
    content_types = ContentType.objects.get_for_models(
        *base_models, for_concrete_models=False
    )
    total = ReferenceIndex.objects.exclude(
        base_content_type__in=content_types.values()
    ).delete()[0]
    for model, content_type in content_types.items():
        source = model._base_manager.annotate(
            pk_text=Cast("pk", output_field=CharField())
        ).filter(pk_text=OuterRef("object_id"))
        total += (
            ReferenceIndex.objects.filter(base_content_type=content_type)
            .exclude(Exists(source))
            .delete()[0]
        )
    return total
