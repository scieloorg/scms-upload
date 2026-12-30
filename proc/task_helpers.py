"""
Funções de apoio às tarefas de ``proc.tasks`` (que só contém tasks).

- usuário e coleções dos parâmetros das tarefas;
- preparação e seleção dos itens de cada tarefa retomável (ver
  ``tracker.execution.resumable``): são passadas a ``Resumption.pending``, que só as
  chama na primeira execução, porque a continuação já tem os itens no
  checkpoint;
- dados da API dos websites, em cache;
- corpo comum de ``task_publish_journals`` e ``task_publish_issues``.
"""

import sys

from django.contrib.auth import get_user_model
from django.db.models import Q

from collection.choices import PUBLIC, QA
from collection.models import Collection
from migration import controller as migration_controller
from proc.controller import (
    create_or_update_migrated_issue,
    create_or_update_migrated_journal,
)
from proc.article_controller import ClassicWebsiteArticlePidTracker
from proc.models import ArticleProc, IssueProc, JournalProc
from tracker.execution import start_resumable
from publication.api.publication import get_api_data
from tracker import choices as tracker_choices
from tracker.models import UnexpectedEvent

User = get_user_model()


def get_user(user_id, username):
    """Retorna o User por pk ou username; retorna None em caso de falha."""
    try:
        if user_id:
            return User.objects.get(pk=user_id)
        if username:
            return User.objects.get(username=username)
        return None
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "proc.task_helpers.get_user",
                "user_id": user_id,
                "username": username,
            },
        )
        return None


def get_collections(collection_acron):
    """Retorna iterator de Collections filtrado por acron, ou todas se acron for None."""
    try:
        if collection_acron:
            return Collection.objects.filter(acron=collection_acron).iterator()
        else:
            return Collection.objects.iterator()
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "proc.task_helpers.get_collections",
                "collection_acron": collection_acron,
            },
        )
        return []


class ApiDataCache:
    """
    Dados da API dos websites (``get_api_data``) de um tipo de conteúdo,
    em cache por coleção e tipo de website. ``verify`` é acrescentado aos
    dados válidos.
    """

    def __init__(self, content_type, verify=None):
        self.content_type = content_type
        self.verify = verify
        self._cache = {}

    def get(self, collection_id, website_kind, collection=None):
        """
        ``collection`` evita buscar a ``Collection`` de novo; a continuação
        só tem o id, que está no checkpoint.
        """
        key = (collection_id, website_kind)
        if key not in self._cache:
            if collection is None:
                collection = Collection.objects.get(id=collection_id)
            api_data = get_api_data(collection, self.content_type, website_kind)
            if api_data and not api_data.get("error") and self.verify is not None:
                api_data["verify"] = self.verify
            self._cache[key] = api_data
        return self._cache[key]


############################################
# JOURNALS
############################################


def select_journals_of_collection(
    task_exec,
    user_id,
    username,
    collection,
    journal_acron,
    force_update,
    status,
    force_import_acron_id_file,
    force_core_sync,
):
    """
    Preparação de ``task_migrate_and_publish_journals_by_collection``:
    importa os periódicos do site clássico, corrige o status de publicação
    e seleciona os ``JournalProc``. Retorna os ids, em ordem.
    """
    user = get_user(user_id, username)

    classic_website = migration_controller.get_classic_website(collection.acron)

    if classic_website:
        # cria ou atualiza MigratedJournal / JournalProc;
        # só muda JournalProc.migration_status se os dados mudaram
        completed = create_or_update_migrated_journal(
            user,
            collection,
            classic_website,
            force_update or force_import_acron_id_file,
        )
        if not completed:
            # processa o que já foi lido
            task_exec.add_exception("Incomplete reading of title.id")
    # na rotina (sem status explícito), inclui também os periódicos com
    # demanda de sincronização com o core; com status explícito, somente
    # os que têm os status solicitados
    include_core_sync_demand = not status
    status = tracker_choices.get_valid_status(status, force_update)
    JournalProc.fix_publication_status(collection)

    journal_filter = {}
    if journal_acron:
        journal_filter["acron"] = journal_acron

    if force_core_sync:
        journal_proc_ids = set(
            JournalProc.objects.filter(
                collection=collection, **journal_filter
            ).values_list("id", flat=True)
        )
    else:
        journal_proc_ids = JournalProc.select_items_to_process(
            collection,
            status,
            params=journal_filter,
            include_core_sync_demand=include_core_sync_demand,
        )
    return sorted(journal_proc_ids)


############################################
# PUBLICAÇÃO AVULSA (periódicos e fascículos)
############################################


def select_items_to_publish(
    proc_class, content_type, collection_acron, params, force_update, api_data_cache
):
    """
    Corrige o status de publicação de cada coleção e seleciona os itens
    pendentes no QA e no PUBLIC, sem os websites cuja API não está
    disponível. Retorna ``[[collection_id, website_kind, item_id], ...]``.
    """
    pending = []
    for collection in get_collections(collection_acron):
        proc_class.fix_publication_status(collection)
        for website_kind in (QA, PUBLIC):
            api_data = api_data_cache.get(
                collection.id, website_kind, collection=collection
            )
            if not api_data or api_data.get("error"):
                continue
            items = proc_class.items_to_publish(
                website_kind=website_kind,
                content_type=content_type,
                collection=collection,
                force_update=force_update,
                params=params,
            )
            pending.extend(
                [collection.id, website_kind, item_id]
                for item_id in items.values_list("id", flat=True)
            )
    return pending


def schedule_publications(
    task, local_vars, item, proc_class, content_type, params, publish_task
):
    """
    Corpo de ``task_publish_journals`` e ``task_publish_issues``: seleciona
    os itens pendentes (``select_items_to_publish``) e agenda
    ``publish_task`` para cada um.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os
    ``[collection_id, website_kind, item_id]`` ainda não agendados; a
    continuação pula a correção de status e a seleção.
    """
    task_exec, resumption = start_resumable(task, local_vars, item)
    item_id_name = f"{content_type}_proc_id"
    force_update = local_vars["force_update"]
    with resumption.running():
        api_data_cache = ApiDataCache(content_type, verify=local_vars["verify"])
        pending = resumption.pending(
            select_items_to_publish,
            proc_class,
            content_type,
            local_vars["collection_acron"],
            params,
            force_update,
            api_data_cache,
        )
        for collection_id, website_kind, item_id in resumption.each("pending", pending):
            with task_exec.recording_errors(
                item=f"{website_kind} {item_id_name}={item_id}"
            ):
                publish_task.apply_async(
                    kwargs={
                        "user_id": local_vars["user_id"],
                        "username": local_vars["username"],
                        "website_kind": website_kind,
                        item_id_name: item_id,
                        "api_data": api_data_cache.get(collection_id, website_kind),
                        "force_update": force_update,
                    }
                )
                task_exec.total_processed += 1
        resumption.finish()


############################################
# ISSUES
############################################


def select_issues_of_collection(
    task_exec,
    user,
    collection,
    status,
    force_update,
    journal_acron=None,
    issue_folder=None,
    publication_year=None,
):
    """
    Preparação de ``task_migrate_and_publish_issues_by_collection``:
    importa os fascículos do site clássico, corrige o status de publicação
    e seleciona os ``IssueProc`` com os status pedidos. Retorna os ids, em
    ordem.
    """
    classic_website = migration_controller.get_classic_website(collection.acron)
    completed = create_or_update_migrated_issue(
        user, collection, classic_website, force_update
    )
    if not completed:
        # processa o que já foi lido
        task_exec.add_exception("Incomplete reading of issue.id")
    IssueProc.fix_publication_status(collection)
    params = {}
    if journal_acron:
        params["journal_proc__acron"] = journal_acron
    if issue_folder:
        params["issue_folder"] = issue_folder
    if publication_year:
        params["issue__publication_year"] = publication_year
    return sorted(IssueProc.select_items_to_process(collection, status, params=params))


############################################
# ARTICLES
############################################


def _journal_acron_of(item):
    # chave de ordenação de ArticleProc.get_journal_and_issue_proc_ids:
    # ((journal_proc_id, journal_acron), itens)
    return str(item[0][1])


def select_journals_and_issues(
    task_exec,
    user_id,
    username,
    collection_acron_list,
    journal_acron_list,
    publication_year,
    issue_folder,
    force_migrate_document_records,
    force_migrate_document_files,
    status,
):
    """
    Preparação de ``task_migrate_and_publish_articles``: marca para
    reprocessar os artigos com ``sps_pkg.pid_v2`` incorreto e seleciona os
    periódicos e fascículos. Retorna ``[[journal_proc_id, {
    collection_acron, journal_acron, issue_folder, issue_proc_id_list}],
    ...]``, por id do ``JournalProc`` (o acrônimo se repete entre coleções).
    """
    user = get_user(user_id, username)
    response = ArticleProc.mark_to_reproc_item_which_sps_pkg_pid_v2_is_incorrect(
        user,
        journal_acron_list=journal_acron_list,
        collection_acron_list=collection_acron_list,
    )
    task_exec.add_event({
        "operation": "Marked to reproc articles whose sps_pkg.pid_v2 is incorrect",
        "total_marked_to_reproc": len(response.get("marked_to_reproc") or []),
        "total_failures": len(response.get("failures") or {}),
        **response,
    })

    items_to_process = ArticleProc.get_journal_and_issue_proc_ids(
        collection_acron_list=collection_acron_list,
        journal_acron_list=journal_acron_list,
        publication_year=publication_year,
        issue_folder=issue_folder,
        force_migrate_document_records=force_migrate_document_records,
        force_migrate_document_files=force_migrate_document_files,
        status_list=status,
    )
    # acrônimo da coleção de cada JournalProc selecionado
    journal_proc_collection_acron = dict(
        JournalProc.objects.filter(
            id__in=[journal_proc_id for journal_proc_id, _ in items_to_process]
        ).values_list("id", "collection__acron")
    )
    return [
        [
            journal_proc_id,
            {
                "collection_acron": journal_proc_collection_acron.get(journal_proc_id),
                "journal_acron": journal_acron,
                "issue_folder": journal_items.get("issue_folder"),
                "issue_proc_id_list": sorted(
                    journal_items.get("issue_proc_id_list") or []
                ),
            },
        ]
        for (journal_proc_id, journal_acron), journal_items in sorted(
            items_to_process.items(), key=_journal_acron_of
        )
    ]


def select_issues_of_journal(
    task_exec,
    user,
    journal_proc,
    journal_acron,
    issue_proc_id_list,
    force_import_acron_id_file,
):
    """
    Preparação de ``task_migrate_and_publish_articles_by_journal``: corrige
    o status de publicação, importa o acron.id do periódico e seleciona os
    fascículos pedidos mais os com registros novos ou alterados no acron.id.
    Retorna os ids, em ordem.
    """
    ArticleProc.fix_publication_status(journal_proc.collection)
    task_exec.update_total_status(("Updated publication status"))

    # a partir de acron.id, cria ou atualiza JournalAcronIdFile e IdFileRecord,
    # fonte para criar/atualizar ArticleProc
    response = migration_controller.import_journal_acron_id_records(
        user,
        journal_proc,
        force_update=force_import_acron_id_file,
    )

    # resumo da importação: sem repetir params/stats e sem a lista
    # completa de fascículos do acron.id (só os pendentes)
    id_file_data = response.get("journal_id_file_data") or {}
    id_file_exceptions = response.get("exceptions") or []
    imported = {
        "operation": "Imported journal acron.id",
        "source_path": response.get("source_path"),
        "acron_id_last_updated": id_file_data.get("journal_id_file_last_updated"),
        "records_last_updated": id_file_data.get("id_file_record_last_updated"),
        **(response.get("stats") or {}),
        "pending_issue_pids": id_file_data.get("pending_issue_pids") or [],
        "pending_issue_proc_id_list": response.get("issue_proc_id_list") or [],
        "total_exceptions": len(id_file_exceptions),
    }
    if response.get("message"):
        imported["message"] = response["message"]
    if id_file_exceptions:
        imported["exceptions"] = id_file_exceptions
    task_exec.add_event(imported)
    if response.get("traceback"):
        task_exec.add_exception(response["traceback"], item=journal_acron)

    task_exec.update_total_status(label="Status after importing acron.id")

    requested_issue_proc_ids = set(issue_proc_id_list or [])
    pending_issue_proc_ids = set(response.get("issue_proc_id_list") or [])
    selected = sorted(requested_issue_proc_ids | pending_issue_proc_ids)
    task_exec.add_event({
        "operation": "Selected issues to process",
        "total_issues": len(selected),
        "total_requested": len(requested_issue_proc_ids),
        "total_pending_in_acron_id": len(pending_issue_proc_ids),
    })
    return selected


def select_issues_to_publish_articles(
    collection_acron, journal_acron, issue_folder, publication_year, issue_proc_id
):
    """
    Preparação de ``task_publish_articles``: corrige o status de publicação
    dos artigos das coleções e seleciona os ``IssueProc``. Retorna os ids.
    """
    for collection in get_collections(collection_acron):
        ArticleProc.fix_publication_status(collection)
    return IssueProc.select_items(
        collection_acron=collection_acron,
        journal_acron=journal_acron,
        issue_folder=issue_folder,
        publication_year=publication_year,
        issue_proc_id=issue_proc_id,
    ).values_list("id", flat=True)


############################################
# CHECKS
############################################


def select_articles_to_track(task_exec, user_id, username, collection, force_update):
    """
    Preparação de ``task_track_classic_website_article_pids_for_collection``:
    atualiza o ``pid_status`` dos ``ArticleProc`` da coleção e seleciona os
    que precisam de verificação. Retorna
    ``[[article_proc_id, article_id, collection_id], ...]``.
    """
    user = get_user(user_id=user_id, username=username)
    tracker = ClassicWebsiteArticlePidTracker(user, collection)
    task_exec.add_event(tracker.update_pid_status())
    return [
        [article_proc.id, article_proc.article.id, article_proc.collection.id]
        for article_proc in ArticleProc.items_to_check_url_and_content(
            collection, force_update
        )
        if article_proc.article
    ]


def select_articles_to_check(
    task_exec,
    issn_print,
    issn_electronic,
    issue_folder,
    publication_year,
    article_pid_v3,
    collection_acron,
):
    """
    Seleção de ``task_check_articles_availability``: retorna
    ``[[article_proc_id, article_id, collection_id], ...]``; os
    ``ArticleProc`` sem ``Article`` são ignorados e contados no evento.
    """
    article_params = {}
    if article_pid_v3:
        article_params["sps_pkg__pid_v3"] = article_pid_v3
    if publication_year:
        article_params["issue_proc__issue__publication_year"] = publication_year
    if issue_folder:
        article_params["issue_proc__issue__issue_folder"] = issue_folder
    if collection_acron:
        article_params["collection__acron"] = collection_acron

    q = Q()
    if issn_print:
        q |= Q(
            issue_proc__journal_proc__journal__official_journal__issn_print=issn_print
        )
    if issn_electronic:
        q |= Q(
            issue_proc__journal_proc__journal__official_journal__issn_electronic=issn_electronic
        )

    rows = ArticleProc.objects.filter(q, **article_params).order_by("id").values_list(
        "id", "article_id", "collection_id"
    )
    pending = []
    without_article = 0
    for article_proc_id, article_id, collection_id in rows:
        if not article_id:
            without_article += 1
            continue
        pending.append([article_proc_id, article_id, collection_id])
    task_exec.add_event({
        "operation": "Selected articles to check",
        "total": len(pending),
        "total_without_article": without_article,
    })
    return pending
