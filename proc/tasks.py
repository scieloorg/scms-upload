"""
Tasks Celery do módulo proc.

Organização hierárquica das tasks de migração e publicação:

  Journals:
    task_migrate_and_publish_journals
      └─ task_migrate_and_publish_journals_by_collection (por coleção)
          └─ task_migrate_and_publish_journal (por periódico)
    task_publish_journals
      └─ task_publish_journal (por periódico)

  Issues:
    task_migrate_and_publish_issues
      └─ task_migrate_and_publish_issues_by_collection (por coleção)
          └─ task_migrate_and_publish_issue (por fascículo)
              └─ task_publish_issue (por website: QA e PUBLIC)
    task_publish_issues
      └─ task_publish_issue (por fascículo)

  Articles:
    task_migrate_and_publish_articles
      └─ task_migrate_and_publish_articles_by_journal (por periódico)
          ├─ task_fix_issue_articles (síncrono, por fascículo selecionado,
          │   antes de agendar a migração; corrige/exclui registros
          │   duplicados ou com sps_pkg.collection_pid_v2 ausente)
          └─ task_migrate_and_publish_articles_by_issue (por fascículo)
              └─ task_publish_issue_articles (publica artigos + sincroniza issue)
                  ├─ task_publish_article (por artigo, síncrono)
                  │   └─ task_check_article_webpages (verifica disponibilidade
                  │       e já atualiza o pid_status diretamente; ver nota)
                  └─ task_sync_issue (sincroniza fascículo no site)

  Publicação avulsa (somente publicação, sem migração):
    task_publish_articles
      └─ task_publish_issue_articles (por fascículo)

  Verificação de disponibilidade (em lote):
    task_check_articles_availability
      └─ task_check_article_webpages (por artigo × website; atualiza o
          pid_status diretamente ao final, sem despachar outra task)

  NOTA: neste arquivo, ``task_check_article_page_availability`` e
  ``task_update_article_proc_availability`` não são chamadas por nenhuma
  outra task (nenhum ``.delay``/``.apply_async``/chamada direta as
  referencia). Elas podem estar sendo usadas como callbacks de uma
  Celery chain/chord montada fora deste módulo (ex.: a partir de
  ``ArticleWebPage``/``Article.check_availability``) ou podem ser código
  órfão remanescente de uma versão anterior do fluxo — vale confirmar
  antes de assumir que compõem o pipeline ativo.

  Rastreamento de PIDs do site clássico:
    task_track_classic_website_article_pids
      └─ task_track_classic_website_article_pids_for_collection (por coleção)
          └─ task_track_article_page_url_and_content (por artigo)

  Verificação no site clássico (migração):
    task_check_migrated_article

  Utilitários:
    task_fetch_and_create_journal
    task_fix_issue_articles
    task_remove_duplicate_issues
    task_check_main_article_page_availability

Este módulo só contém tasks. O que as apoia fica em:

- tracker.execution: registro da execução no TaskTracker (TaskExecution) e
  retomada após interrupção (Resumption, start_resumable);
- proc.task_execution: ProcTaskExecution, o registro com a distribuição de
  status de journal, issue e article;
- proc.task_helpers: usuário, coleções, seleção dos itens e dados da API;
- proc.problem_report: escopo e agendamento do relatório de problemas.
"""

import logging
import sys
import traceback
from operator import attrgetter

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils.translation import gettext_lazy as _

from article.models import Article, ArticleCollection, ArticleWebPage
from journal.models import Journal
from issue.models import Issue
from collection.choices import PUBLIC, QA
from collection.models import Collection, WebSiteConfiguration
from config import celery_app
from migration import controller as migration_controller
from migration import choices as migration_choices
from package.models import SPSPkg
from proc.controller import fetch_and_create_journal, migrate_issue
from proc.models import ArticleProc, IssueProc, JournalProc
from proc.problem_report import (
    PROBLEM_REPORT_ITEM_TYPES,
    PROBLEM_REPORT_MAX_WAIT_HOURS,
    PROBLEM_REPORT_QUIET_MINUTES,
    now_iso,
    problem_report_scope,
    schedule_problem_report,
    scope_is_busy,
)
from proc.task_execution import ProcTaskExecution
from proc.task_helpers import (
    get_collections,
    get_user,
    schedule_publications,
    select_articles_to_check,
    select_articles_to_track,
    select_issues_of_collection,
    select_issues_of_journal,
    select_issues_to_publish_articles,
    select_journals_and_issues,
    select_journals_of_collection,
)
from publication.api.document import publish_article
from publication.api.issue import publish_issue, sync_issue
from publication.api.journal import publish_journal
from publication.api.publication import get_api_data
from tracker import choices as tracker_choices
from tracker.execution import TaskExecution, start_resumable, task_options
from tracker.models import UnexpectedEvent

User = get_user_model()


############################################
# JOURNALS
############################################


@celery_app.task(bind=True)
def task_migrate_and_publish(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    publication_year=None,
    issue_folder=None,
    force_update=False,
    force_import_acron_id_file=False,
    force_migrate_document_records=False,
):
    """Obsoleta. Use task_migrate_and_publish_journals, _issues ou _articles."""
    logging.info("task_migrate_and_publish is discontinued")
    logging.info("Use task_migrate_and_publish_journals")
    logging.info("Use task_migrate_and_publish_issues")
    logging.info("Use task_migrate_and_publish_articles")


@celery_app.task(bind=True)
def task_migrate_and_publish_journals(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    force_update=False,
    status=None,
    # sem efeito: lembrete, no agendamento, dos valores aceitos em status
    valid_status=None,
    force_import_acron_id_file=False,
    force_core_sync=False,
    generate_problem_report=True,
    problem_report_max_items=None,
):
    """
    Ponto de entrada para migração e publicação de periódicos.

    Agenda task_migrate_and_publish_journals_by_collection para cada coleção.
    Se ``generate_problem_report``, agenda ``task_generate_problem_report``
    para quando a execução terminar.
    """
    started_at = now_iso()
    try:
        task_params = {
            "task": "proc.tasks.task_migrate_and_publish_journals",
            "user_id": user_id,
            "username": username,
            "collection_acron": collection_acron,
            "journal_acron": journal_acron,
            "force_update": force_update,
            "status": status,
            "force_import_acron_id_file": force_import_acron_id_file,
            "force_core_sync": force_core_sync,
        }
        for collection in get_collections(collection_acron):
            task_migrate_and_publish_journals_by_collection.delay(
                user_id=user_id,
                username=username,
                collection_acron=collection.acron,
                journal_acron=journal_acron,
                force_update=force_update,
                status=status,
                force_import_acron_id_file=force_import_acron_id_file,
                force_core_sync=force_core_sync,
            )
        if generate_problem_report:
            schedule_problem_report(
                "proc.tasks.task_migrate_and_publish_journals",
                "journals",
                user_id=user_id,
                username=username,
                collection_acron=collection_acron,
                journal_acron=journal_acron,
                updated_from=started_at,
                max_items=problem_report_max_items,
            )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            action="proc.tasks.task_migrate_and_publish_journals",
            item=collection_acron,
            e=e,
            exc_traceback=exc_traceback,
            detail={"task_params": task_params},
        )


@celery_app.task(**task_options())
def task_migrate_and_publish_journals_by_collection(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    force_update=False,
    status=None,
    force_import_acron_id_file=False,
    force_core_sync=False,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Migra e publica periódicos de uma coleção.

    Importa dados do site clássico e agenda uma tarefa de migração e
    publicação para cada periódico selecionado.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os periódicos
    ainda não agendados (``pending``); a continuação pula a importação e a
    seleção.
    """
    task_exec, resumption = start_resumable(self, locals(), item=collection_acron)
    with resumption.running():
        collection = Collection.objects.get(acron=collection_acron)
        journal_proc_ids = resumption.pending(
            select_journals_of_collection,
            task_exec,
            user_id,
            username,
            collection,
            journal_acron,
            force_update,
            status,
            force_import_acron_id_file,
            force_core_sync,
        )
        status = tracker_choices.get_valid_status(status, force_update)
        if not journal_proc_ids:
            return resumption.finish()

        qa_api_data = get_api_data(collection, "journal", QA)
        public_api_data = get_api_data(collection, "journal", PUBLIC)
        for journal_proc_id in resumption.each("pending", journal_proc_ids):
            task_migrate_and_publish_journal.apply_async(
                kwargs=dict(
                    user_id=user_id,
                    username=username,
                    journal_proc_id=journal_proc_id,
                    force_update=force_update,
                    force_core_sync=force_core_sync,
                    collection_acron=collection.acron,
                    qa_api_data=qa_api_data,
                    public_api_data=public_api_data,
                    status=status,
                )
            )
            task_exec.total_processed += 1
        resumption.finish(data={"scheduled": journal_proc_ids})


@celery_app.task(bind=True)
def task_migrate_and_publish_journal(
    self,
    user_id=None,
    username=None,
    journal_proc_id=None,
    force_update=False,
    force_core_sync=False,
    collection_acron=None,
    qa_api_data=None,
    public_api_data=None,
    status=None,
):
    """
    Migra (se ``migration_status`` em ``status``, se há demanda de
    sincronização com o core ou se ``force_core_sync``) e publica um único
    periódico (JournalProc). A decisão usa os status no momento da execução.

    Fonte dos dados na migração:
    - core, se ``force_core_sync`` ou se o JournalProc não tem dados do
      site clássico (``migrated_data``), como os de coleções sem site
      clássico; se o periódico continuar sem sincronização, torna-se BLOCKED
    - site clássico, nos demais casos, pois por ora seus dados são os mais
      atuais (a migração atende a demanda: core_synchronized=True)

    Após a migração, se ``migration_status=DONE``, publica em sequência no
    QA e no PUBLIC, conforme ``qa_ws_status``/``public_ws_status`` estejam
    em ``status`` (ver ``BaseProc.publish_on_websites``).

    Retorna True se o periódico está migrado e as publicações solicitadas
    foram concluídas.
    """
    detail = {}
    event = None
    journal_proc = None
    try:
        user = get_user(user_id, username)
        journal_proc = JournalProc.objects.get(id=journal_proc_id)
        status = tracker_choices.get_valid_status(status, force_update)

        event = journal_proc.start(user, "migrate and publish journal")
        migrate = (
            force_core_sync
            or journal_proc.migration_status in status
            or journal_proc.needs_core_sync
        )

        issn_electronic = journal_proc.issn_electronic
        issn_print = journal_proc.issn_print
        # sem ISSN, a consulta ao core retornaria todos os periódicos da coleção
        use_core = (issn_electronic or issn_print) and (
            force_core_sync or (migrate and not journal_proc.migrated_data)
        )
        if use_core:
            fetch_and_create_journal(
                user,
                collection_acron=collection_acron,
                issn_electronic=issn_electronic,
                issn_print=issn_print,
                force_update=True,
            )
            journal_proc.refresh_from_db()
            detail["journal_data_source"] = "core data"
            if journal_proc.needs_core_sync or not journal_proc.journal:
                # o core não tem o periódico ou a coleta não foi concluída;
                # BLOCKED evita nova tentativa a cada execução da rotina
                # (reprocessar com status=["BLOCKED"] ou force_core_sync)
                journal_proc.migration_status = tracker_choices.PROGRESS_STATUS_BLOCKED
                journal_proc.save()
                detail["error"] = "journal not synchronized with core data"
        elif migrate and journal_proc.migrated_data:
            journal_proc.create_or_update_item(
                user, force_update, migration_controller.create_or_update_journal
            )
            detail["journal_data_source"] = "classic website data"
        elif migrate:
            # sem dados do site clássico e sem ISSN para consultar o core:
            # aguarda os dados do title (ao chegarem, torna-se REPROC)
            journal_proc.migration_status = tracker_choices.PROGRESS_STATUS_PENDING
            journal_proc.save()
            detail["journal_data_source"] = None
            detail["error"] = "no classic website data and no ISSN to fetch core data"

        detail["migration_status"] = journal_proc.migration_status
        migrated = (
            journal_proc.migration_status == tracker_choices.PROGRESS_STATUS_DONE
        )
        published = True
        if migrated:
            publication_status = JournalProc.get_status_to_publish(
                status, migrated=migrate
            )
            publication = journal_proc.publish_on_websites(
                user,
                publish_journal,
                "journal",
                qa_api_data,
                public_api_data,
                publication_status,
                force_update,
            )
            detail["publication"] = publication
            published = all(
                item.get("completed", True) for item in publication.values()
            )

        completed = migrated and published
        event.finish(user, completed=completed, detail=detail)
        return completed
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        if event:
            event.finish(
                user,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
                detail=detail,
            )
        else:
            UnexpectedEvent.create(
                action="proc.tasks.task_migrate_and_publish_journal",
                item=f"{journal_proc or journal_proc_id}",
                e=e,
                exc_traceback=exc_traceback,
                detail=detail,
            )
        return False


@celery_app.task(**task_options())
def task_publish_journals(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    force_update=False,
    verify=False,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Agenda publicação de periódicos pendentes nos sites QA e PUBLIC.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os pares
    ``[collection_id, website_kind, journal_proc_id]`` ainda não agendados
    (``pending``); a continuação pula a correção de status e a seleção.
    """
    params = {"acron": journal_acron} if journal_acron else {}
    schedule_publications(
        self,
        locals(),
        f"{collection_acron}-{journal_acron}",
        JournalProc,
        "journal",
        params,
        task_publish_journal,
    )


@celery_app.task(bind=True)
def task_publish_journal(
    self,
    user_id=None,
    username=None,
    website_kind=None,
    journal_proc_id=None,
    api_data=None,
    force_update=None,
):
    """
    Publica um periódico individual no site QA ou PUBLIC via API.

    Delega para ``JournalProc.publish``, que atualiza ``qa_ws_status`` ou
    ``public_ws_status`` conforme o resultado da chamada à API.
    """
    try:
        user = get_user(user_id, username)
        journal_proc = JournalProc.objects.get(pk=journal_proc_id)
        event = journal_proc.start(user, "proc.tasks.publish_journal")
        journal_proc.publish(
            user,
            publish_journal,
            content_type="journal",
            website_kind=website_kind,
            api_data=api_data,
            force_update=force_update,
        )
        event.finish(user, completed=True)
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        try:
            event.finish(
                user,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
            )
        except Exception:
            UnexpectedEvent.create(
                action="proc.tasks.publish_journal",
                item=f"{journal_proc_id}",
                e=e,
                exc_traceback=exc_traceback,
                detail={
                    "task": "proc.tasks.publish_journal",
                    "user_id": user_id,
                    "username": username,
                    "website_kind": website_kind,
                    "journal_proc_id": journal_proc_id,
                },
            )


############################################
# ISSUES
############################################


@celery_app.task(bind=True)
def task_migrate_and_publish_issues(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    publication_year=None,
    issue_folder=None,
    status=None,
    # sem efeito: lembrete, no agendamento, dos valores aceitos em status
    valid_status=None,
    force_update=False,
    force_migrate_document_records=False,
    generate_problem_report=True,
    problem_report_max_items=None,
):
    """
    Ponto de entrada para migração e publicação de fascículos.

    Agenda task_migrate_and_publish_issues_by_collection para cada coleção.
    Se ``generate_problem_report``, agenda ``task_generate_problem_report``
    para quando a execução terminar.
    """
    started_at = now_iso()
    task_params = {
        "user_id": user_id,
        "username": username,
        "collection_acron": collection_acron,
        "journal_acron": journal_acron,
        "publication_year": publication_year,
        "issue_folder": issue_folder,
        "status": status,
        "force_update": force_update,
        "force_migrate_document_records": force_migrate_document_records,
    }
    try:
        user = get_user(user_id, username)
        for collection in get_collections(collection_acron):
            task_params["collection_acron"] = collection.acron
            task_migrate_and_publish_issues_by_collection.delay(**task_params)
        if generate_problem_report:
            schedule_problem_report(
                "proc.tasks.task_migrate_and_publish_issues",
                "issues",
                user_id=user_id,
                username=username,
                collection_acron=collection_acron,
                journal_acron=journal_acron,
                publication_year=publication_year,
                issue_folder=issue_folder,
                updated_from=started_at,
                max_items=problem_report_max_items,
            )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            action="proc.tasks.task_migrate_and_publish_issues",
            item=f"{collection_acron}-{journal_acron}-{issue_folder}-{publication_year}",
            e=e,
            exc_traceback=exc_traceback,
            detail=task_params,
        )


@celery_app.task(**task_options())
def task_migrate_and_publish_issues_by_collection(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    publication_year=None,
    issue_folder=None,
    status=None,
    # sem efeito: lembrete, no agendamento, dos valores aceitos em status
    valid_status=None,
    force_update=False,
    force_migrate_document_records=False,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Migra e publica fascículos de uma coleção.

    Importa dados do site clássico via ``create_or_update_migrated_issue``,
    seleciona (``IssueProc.select_items_to_process``) somente os
    ``IssueProc`` cujos status estão em ``status`` e agenda
    ``task_migrate_and_publish_issue`` para cada um, de modo que o limite
    de tempo das tarefas se aplique a cada fascículo e não à coleção.

    ``total_processed`` é o número de fascículos agendados; o resultado de
    cada um fica registrado nos eventos do próprio ``IssueProc``.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os ``IssueProc``
    ainda não agendados (``pending``); a continuação pula a importação,
    a correção de status e a seleção.
    """
    task_exec, resumption = start_resumable(
        self,
        locals(),
        item=f"{collection_acron}-{journal_acron}-{issue_folder}-{publication_year}",
    )
    with resumption.running():
        user = get_user(user_id, username)
        collection = Collection.objects.get(acron=collection_acron)
        status = tracker_choices.get_valid_status(status, force_update)

        issue_proc_ids = resumption.pending(
            select_issues_of_collection,
            task_exec,
            user,
            collection,
            status,
            force_update,
            journal_acron=journal_acron,
            issue_folder=issue_folder,
            publication_year=publication_year,
        )
        if not issue_proc_ids:
            return resumption.finish()

        qa_api_data = get_api_data(collection, "issue", QA)
        public_api_data = get_api_data(collection, "issue", PUBLIC)
        for issue_proc_id in resumption.each("pending", issue_proc_ids):
            task_migrate_and_publish_issue.apply_async(
                kwargs=dict(
                    user_id=user_id,
                    username=username,
                    issue_proc_id=issue_proc_id,
                    force_update=force_update,
                    qa_api_data=qa_api_data,
                    public_api_data=public_api_data,
                    status=status,
                )
            )
            task_exec.total_processed += 1
        resumption.finish()


@celery_app.task(bind=True)
def task_migrate_and_publish_issue(
    self,
    user_id=None,
    username=None,
    issue_proc_id=None,
    force_update=False,
    qa_api_data=None,
    public_api_data=None,
    status=None,
):
    """
    Migra (se ``migration_status`` em ``status``) um único fascículo
    (IssueProc) e agenda ``task_publish_issue`` no QA/PUBLIC somente se
    ``qa_ws_status``/``public_ws_status`` estiver em ``status`` (ou se o
    fascículo acabou de ser migrado; ver ``BaseProc.get_status_to_publish``).
    A decisão usa os status no momento da execução.

    Não publica se a migração não foi concluída. A falha, inclusive
    ``SoftTimeLimitExceeded``, é registrada por ``migrate_issue`` nos eventos
    do IssueProc, que fica BLOCKED. Não se cria aqui outro evento: por ser
    anterior ao da falha, seria tomado como a causa no relatório de problemas.

    Retorna True se o fascículo está migrado e as publicações solicitadas
    foram agendadas.
    """
    issue_proc = None
    try:
        user = get_user(user_id, username)
        issue_proc = IssueProc.objects.get(pk=issue_proc_id)
        status = tracker_choices.get_valid_status(status, force_update)

        # decide com o status atual; a migração altera os de publicação
        migrate = issue_proc.migration_status in status
        if migrate:
            migrate_issue(user, issue_proc, force_update)
        if issue_proc.migration_status != tracker_choices.PROGRESS_STATUS_DONE:
            return False
        if not issue_proc.journal_proc:
            raise ValueError(f"Unable to publish {issue_proc}: missing journal_proc")

        publication_status = IssueProc.get_status_to_publish(status, migrated=migrate)
        websites = (
            (QA, qa_api_data, issue_proc.qa_ws_status),
            (PUBLIC, public_api_data, issue_proc.public_ws_status),
        )
        for website_kind, api_data, website_status in websites:
            if not api_data or api_data.get("error"):
                continue
            if website_status not in publication_status:
                continue
            task_publish_issue.apply_async(
                kwargs=dict(
                    user_id=user_id,
                    username=username,
                    website_kind=website_kind,
                    issue_proc_id=issue_proc.id,
                    api_data=api_data,
                    force_update=force_update,
                )
            )
        return True
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            action="proc.tasks.task_migrate_and_publish_issue",
            item=f"{issue_proc or issue_proc_id}",
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "issue_proc_id": issue_proc_id,
                "force_update": force_update,
                "status": status,
            },
        )
        return False


@celery_app.task(**task_options())
def task_publish_issues(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    issue_folder=None,
    publication_year=None,
    force_update=False,
    verify=False,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Agenda publicação de fascículos pendentes nos sites QA e PUBLIC.

    Itera coleções e tipos de website; para cada par agenda ``task_publish_issue``
    somente para os IssueProcs com status pendente.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os pares
    ``[collection_id, website_kind, issue_proc_id]`` ainda não agendados
    (``pending``); a continuação pula a correção de status e a seleção.
    """
    params = {}
    if journal_acron:
        params["journal_proc__acron"] = journal_acron
    if issue_folder:
        params["issue_folder"] = str(issue_folder)
    if publication_year:
        params["issue__publication_year"] = str(publication_year)
    schedule_publications(
        self,
        locals(),
        f"{collection_acron}-{journal_acron}-{issue_folder}-{publication_year}",
        IssueProc,
        "issue",
        params,
        task_publish_issue,
    )


@celery_app.task(bind=True)
def task_publish_issue(
    self,
    user_id=None,
    username=None,
    website_kind=None,
    issue_proc_id=None,
    api_data=None,
    force_update=None,
):
    """
    Publica um fascículo individual no site QA ou PUBLIC via API.

    Delega para ``IssueProc.publish``, que atualiza ``qa_ws_status`` ou
    ``public_ws_status`` conforme o resultado da chamada à API.
    """
    try:
        user = get_user(user_id, username)
        issue_proc = IssueProc.objects.get(pk=issue_proc_id)
        event = issue_proc.start(user, "proc.tasks.publish_issue")
        issue_proc.publish(
            user,
            publish_issue,
            content_type="issue",
            website_kind=website_kind,
            api_data=api_data,
            force_update=force_update,
        )
        event.finish(user=user, completed=True)
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        try:
            event.finish(
                user=user,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
            )
        except Exception:
            UnexpectedEvent.create(
                item=f"{issue_proc_id}",
                action="proc.tasks.publish_issue",
                e=e,
                exc_traceback=exc_traceback,
                detail={
                    "task": "proc.tasks.publish_issue",
                    "user_id": user_id,
                    "username": username,
                    "website_kind": website_kind,
                    "issue_proc_id": issue_proc_id,
                },
            )


############################################
# ARTICLES
############################################


@celery_app.task(**task_options())
def task_migrate_and_publish_articles(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    collection_acron_list=None,
    journal_acron_list=None,
    publication_year=None,
    issue_folder=None,
    status=None,
    # sem efeito: lembrete, no agendamento, dos valores aceitos em status
    valid_status=None,
    force_update=False,
    force_import_acron_id_file=False,
    force_migrate_document_records=False,
    force_migrate_document_files=False,
    skip_migrate_pending_document_records=False,
    delete_article_which_is_duplicated=False,
    delete_article_which_sps_pkg_is_missing=False,
    delete_sps_pkg_which_is_duplicated=False,
    delete_sps_pkg_which_ppx_is_missing=False,
    delete_article_procs_which_sps_pkg_is_missing=False,
    delete_article_procs_which_is_duplicated=False,
    generate_problem_report=True,
    problem_report_max_items=None,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Ponto de entrada para migração e publicação de artigos.

    Consolida ``collection_acron``/``collection_acron_list`` e
    ``journal_acron``/``journal_acron_list`` em listas únicas e resolve
    quais periódicos (e, opcionalmente, quais fascículos) serão
    processados:

    - Se ``publication_year`` ou ``issue_folder`` forem informados,
      seleciona ``IssueProc`` via ``IssueProc.select_items`` (filtrando
      também por ``article_status_list=PROGRESS_STATUS_REGULAR_TODO``,
      isto é, fascículos cujo ``docs_status``/``files_status`` indica que
      há artigos pendentes de migração ou reprocessamento) e agrupa os
      ``issue_proc_id`` por periódico.
    - Caso contrário, seleciona todos os ``JournalProc`` com
      ``has_issue_proc=True`` (nenhum fascículo específico é fixado; a
      seleção de fascículos/artigos fica a cargo de
      ``task_migrate_and_publish_articles_by_journal``).

    Para cada periódico resultante, agenda
    ``task_migrate_and_publish_articles_by_journal`` repassando
    ``issue_proc_id_list`` (quando aplicável) e os demais parâmetros de
    controle de migração/exclusão.

    Parameters
    ----------
    collection_acron / collection_acron_list : str / list, optional
        Coleção(ões) a processar; combinados em uma única lista.
    journal_acron / journal_acron_list : str / list, optional
        Periódico(s) a processar; combinados em uma única lista.
    publication_year / issue_folder : int / str, optional
        Quando informados, restringem o processamento a fascículos
        específicos (via ``IssueProc.select_items``) em vez de todos os
        fascículos do periódico.
    status : list, optional
        Lista de status usada para selecionar itens pendentes; resolvida
        por ``tracker_choices.get_valid_status(status, force_update)``.
    valid_status : list, optional
        Sem efeito. Presente no agendamento apenas como lembrete dos
        valores aceitos em ``status``.
    force_update : bool, default False
        Se True, ignora o filtro de status e força reprocessamento.
    force_import_acron_id_file : bool, default False
        Repassado até ``controller.import_journal_acron_id_records``
        (via ``task_migrate_and_publish_articles_by_journal``) para
        forçar a reimportação do arquivo acron.id.
    force_migrate_document_records / force_migrate_document_files : bool, default False
        Repassados até ``IssueProc.migrate_document_records`` /
        ``migrate_document_files`` para forçar a remigração de registros
        e arquivos de documento.
    skip_migrate_pending_document_records : bool, default False
        Reservado; não é utilizado no corpo atual desta task.
    delete_article_which_is_duplicated : bool, default False
        Repassado até ``task_fix_issue_articles`` / ``Article.exclude_invalid_records``:
        remove ``Article`` duplicados (mantém 1).
    delete_article_which_sps_pkg_is_missing : bool, default False
        Repassado até ``task_fix_issue_articles``: controla se a exclusão
        de registros inválidos deve ser executada mesmo quando a
        reconciliação de ``sps_pkg.collection_pid_v2`` reportar falhas (ver docstring
        de ``task_fix_issue_articles``).
    delete_sps_pkg_which_is_duplicated / delete_sps_pkg_which_ppx_is_missing : bool, default False
        Repassados até ``task_fix_issue_articles`` / ``SPSPkg.exclude_invalid_records``:
        removem ``SPSPkg`` duplicados ou sem ``ppx`` associado.
    delete_article_procs_which_sps_pkg_is_missing / delete_article_procs_which_is_duplicated : bool, default False
        Repassados até ``task_fix_issue_articles`` / ``ArticleProc.exclude_invalid_records``:
        removem ``ArticleProc`` duplicados ou sem ``sps_pkg`` associado.
    problem_report_max_items : int, optional
        Máximo de itens com problema do relatório automático (conforme a
        capacidade da máquina; padrão ``ProblemReport.DEFAULT_MAX_ITEMS``).
    generate_problem_report : bool, default True
        Agenda ``task_generate_problem_report`` (fascículos + artigos do
        escopo) para quando a execução disparada terminar; o relatório
        considera os itens atualizados desde o início desta execução.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os periódicos ainda
    não agendados (``pending``, com os fascículos selecionados de cada um) e
    o início da primeira execução (``started_at``, para o relatório de
    problemas); a continuação pula a marcação para reprocessar e a seleção.
    """
    title = f"{collection_acron or collection_acron_list}-{journal_acron or journal_acron_list}-{issue_folder}-{publication_year}"
    task_exec, resumption = start_resumable(self, locals(), item=title)
    # início da primeira execução, para o relatório de problemas
    started_at = resumption.state.setdefault("started_at", now_iso())
    with resumption.running():
        journal_acron_list = journal_acron_list or []
        if journal_acron:
            journal_acron_list += [journal_acron]
        collection_acron_list = collection_acron_list or []
        if collection_acron:
            collection_acron_list += [collection_acron]
        status = tracker_choices.get_valid_status(status, force_update)

        pending = resumption.pending(
            select_journals_and_issues,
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
        )
        total_issues_to_process = sum(
            len(items["issue_proc_id_list"]) for _, items in pending
        )
        task_exec.add_event({
            "operation": "Selected journals and issues to process",
            "total_journals": len(pending),
            "total_issues": total_issues_to_process,
        })
        task_exec.add_number("total_issues_to_process", total_issues_to_process)

        for journal_proc_id, journal_items in resumption.each("pending", pending):
            task_migrate_and_publish_articles_by_journal.delay(
                user_id=user_id,
                username=username,
                collection_acron=journal_items["collection_acron"],
                journal_acron=journal_items["journal_acron"],
                journal_proc_id=journal_proc_id,
                issue_folder=journal_items.get("issue_folder"),
                publication_year=publication_year,
                issue_proc_id_list=journal_items["issue_proc_id_list"],
                status=status,
                force_update=force_update,
                force_import_acron_id_file=force_import_acron_id_file,
                force_migrate_document_records=force_migrate_document_records,
                force_migrate_document_files=force_migrate_document_files,
            )
            task_exec.total_processed += 1

        task_exec.add_event({
            "operation": "Scheduled task_migrate_and_publish_articles_by_journal",
            "total_scheduled": task_exec.total_processed,
        })
        # o relatório de problemas fica para a última continuação
        if (
            generate_problem_report
            and not resumption.stopped
            and (task_exec.total_processed or resumption.resuming)
        ):
            schedule_problem_report(
                "proc.tasks.task_migrate_and_publish_articles",
                "articles",
                user_id=user_id,
                username=username,
                collection_acron_list=collection_acron_list,
                journal_acron_list=journal_acron_list,
                publication_year=publication_year,
                issue_folder=issue_folder,
                updated_from=started_at,
                max_items=problem_report_max_items,
            )
        resumption.finish(data={"scheduled": dict(pending)})


@celery_app.task(**task_options())
def task_migrate_and_publish_articles_by_journal(
    self,
    user_id=None,
    username=None,
    journal_proc_id=None,
    issue_proc_id_list=None,
    collection_acron=None,
    journal_acron=None,
    publication_year=None,
    issue_folder=None,
    status=None,
    force_update=False,
    force_import_acron_id_file=False,
    force_migrate_document_records=False,
    force_migrate_document_files=False,
    delete_article_which_is_duplicated=False,
    delete_article_which_sps_pkg_is_missing=False,
    delete_sps_pkg_which_is_duplicated=False,
    delete_sps_pkg_which_ppx_is_missing=False,
    delete_article_procs_which_sps_pkg_is_missing=False,
    delete_article_procs_which_is_duplicated=False,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Migra e publica artigos de um periódico: seleciona fascículos/artigos
    pendentes, corrige inconsistências e agenda a migração por fascículo.

    Fluxo:

    1. ``ArticleProc.fix_publication_status``: normaliza ``qa_ws_status``/``public_ws_status``
       dos artigos conforme os websites habilitados na coleção.
    2. ``controller.import_journal_acron_id_records``: importa/atualiza o
       arquivo acron.id do periódico (respeitando ``force_import_acron_id_file``).
    3. Fascículos a processar: os de ``issue_proc_id_list`` (selecionados
       por ``task_migrate_and_publish_articles`` via
       ``ArticleProc.get_journal_and_issue_proc_ids``) e os com registros
       novos ou alterados no acron.id (``issue_proc_id_list`` da resposta
       de ``import_journal_acron_id_records``).
    4. Para cada fascículo, executa **de forma síncrona**
       ``task_fix_issue_articles`` (corrige/exclui ``SPSPkg``/``Article``/``ArticleProc``
       inconsistentes antes da migração) e então agenda, de forma
       assíncrona, ``task_migrate_and_publish_articles_by_issue`` repassando
       a resposta de ``task_fix_issue_articles`` em
       ``exclude_invalid_articles_response``. A decisão de migrar e de
       publicar cada artigo é tomada nessa tarefa.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os fascículos ainda
    não processados (``pending``); a continuação pula os passos 1 a 3.
    """
    task_exec, resumption = start_resumable(
        self,
        locals(),
        item=f"{collection_acron}-{journal_acron}",
        execution_class=ProcTaskExecution,
    )
    with resumption.running():
        if not journal_proc_id:
            raise ValueError("journal_proc_id is required")
        journal_proc = JournalProc.objects.get(id=journal_proc_id)

        user = get_user(user_id, username)
        status = tracker_choices.get_valid_status(status, force_update)

        task_exec.journal_proc_id = journal_proc_id
        task_exec.update_total_status(("Start"))

        issue_proc_ids = resumption.pending(
            select_issues_of_journal,
            task_exec,
            user,
            journal_proc,
            journal_acron,
            issue_proc_id_list,
            force_import_acron_id_file,
        )
        qa_api_data = get_api_data(journal_proc.collection, "issue", "QA")
        public_api_data = get_api_data(journal_proc.collection, "issue", "PUBLIC")

        for issue_proc_id in resumption.each("pending", issue_proc_ids):
            # executa sincronamente a eliminação de registros ArticleProc e Article cujo conteúdo é defeituoso
            response = task_fix_issue_articles(
                issue_proc_id=issue_proc_id,
                username=username,
                user_id=user_id,
                public_api_data=public_api_data,
                delete_article_which_is_duplicated=delete_article_which_is_duplicated,
                delete_article_which_sps_pkg_is_missing=delete_article_which_sps_pkg_is_missing,
                delete_sps_pkg_which_is_duplicated=delete_sps_pkg_which_is_duplicated,
                delete_sps_pkg_which_ppx_is_missing=delete_sps_pkg_which_ppx_is_missing,
                delete_article_procs_which_sps_pkg_is_missing=delete_article_procs_which_sps_pkg_is_missing,
                delete_article_procs_which_is_duplicated=delete_article_procs_which_is_duplicated,
            )
            if isinstance(response, dict) and response.get("traceback"):
                task_exec.add_exception(
                    response["traceback"],
                    item=f"task_fix_issue_articles issue_proc_id={issue_proc_id}",
                )

            task_migrate_and_publish_articles_by_issue.delay(
                user_id=user_id,
                username=username,
                issue_proc_id=issue_proc_id,
                status=status,
                force_update=force_update,
                force_migrate_document_records=force_migrate_document_records,
                force_migrate_document_files=force_migrate_document_files,
                qa_api_data=qa_api_data,
                public_api_data=public_api_data,
                exclude_invalid_articles_response=response,
            )
            task_exec.total_processed += 1
        task_exec.add_event({
            "operation": "Scheduled task_migrate_and_publish_articles_by_issue",
            "total_scheduled": task_exec.total_processed,
        })
        resumption.finish(data={"scheduled_issue_proc_id_list": issue_proc_ids})


@celery_app.task(bind=True)
def task_migrate_and_publish_articles_by_issue(
    self,
    user_id=None,
    username=None,
    issue_proc_id=None,
    status=None,
    force_update=False,
    force_migrate_document_records=False,
    force_migrate_document_files=False,
    qa_api_data=None,
    public_api_data=None,
    exclude_invalid_articles_response=None,
):
    """
    Migra artigos de um fascículo e agenda a publicação deles.

    1. ``issue_proc.migrate_document_records``: cria/atualiza os
       ``ArticleProc`` do fascículo a partir do site clássico (registros
       com novidades, sem ArticleProc ou cujo ArticleProc tem
       ``migration_status`` em ``status``, exceto TODO/REPROC). Os com dados novos
       têm o processo resetado (todas as fases TODO).
    2. ``issue_proc.migrate_document_files``: cria/atualiza os
       ``MigratedFile`` (pacotes SPS) do fascículo via
       ``controller.migrate_issue_files``.
    3. ``ArticleProc.select_items``: seleciona os ``ArticleProc`` com algum
       status em ``status`` (todos, se ``force_update``) e os resetados
       no passo 1.

    Para cada ``ArticleProc`` selecionado, decide com os status atuais:

    - migra (``article_proc.migrate_article``: retoma da primeira fase não
      concluída — XML, pacote SPS/pid provider, Article) se
      ``force_update``, se resetado no passo 1 ou se
      ``article_proc.needs_migration(status)``
    - senão, se já migrado (DONE), apenas o publica

    Falhas individuais são registradas em ``task_exec`` mas não
    interrompem o loop.

    Ao final, agenda (assíncrono) ``task_publish_issue_articles`` com os
    artigos migrados nesta execução e os a apenas publicar, para
    publicá-los e sincronizar o TOC.

    Parameters
    ----------
    issue_proc_id : int
        ID do ``IssueProc`` cujo fascículo será migrado.
    status : list, optional
        Lista de status usada na seleção e na decisão de migrar/publicar.
    force_update : bool, default False
        Se True, ignora o filtro de status ao selecionar artigos e força
        remigração em ``migrate_article``.
    force_migrate_document_records / force_migrate_document_files : bool, default False
        Forçam a remigração de registros/arquivos do fascículo mesmo que
        já tenham sido migrados anteriormente.
    qa_api_data / public_api_data : dict, optional
        Sem efeito: ``task_publish_issue_articles`` obtém os dados de API
        de cada website habilitado.
    exclude_invalid_articles_response : list or dict, optional
        Resultado de ``task_fix_issue_articles`` executado antes desta
        task; apenas registrado no histórico de eventos (``task_exec``).
    """
    task_params = {
        "user_id": user_id,
        "username": username,
        "issue_proc_id": issue_proc_id,
        "status": status,
        "force_update": force_update,
        "force_migrate_document_records": force_migrate_document_records,
        "force_migrate_document_files": force_migrate_document_files,
    }
    task_exec = ProcTaskExecution(
        name="proc.tasks.task_migrate_and_publish_articles_by_issue",
        item=issue_proc_id,
        params=task_params,
    )
    try:
        user = get_user(user_id, username)
        issue_proc = IssueProc.objects.select_related(
            "collection", "journal_proc"
        ).get(id=issue_proc_id)
        status = tracker_choices.get_valid_status(status, force_update)

        task_exec.item = f"{issue_proc} {issue_proc.collection}"

        task_exec.journal_proc_id = issue_proc.journal_proc_id
        task_exec.update_total_status(("Start"), issue_proc_id)

        task_exec.add_event(exclude_invalid_articles_response)

        # a partir do IdFileRecord, cria ou atualiza ArticleProc
        response = issue_proc.migrate_document_records(
            user, force_migrate_document_records, status=status
        )
        # resetados nesta execução (dados novos ou retomada do registro):
        # migrados mesmo que status não inclua TODO/REPROC
        reset_article_proc_ids = set(response.get("reset_article_proc_ids") or [])
        task_exec.add_event({"operation": "migrate_document_records", "response": response})
        task_exec.update_total_status(("Created or updated Article Processing records"), issue_proc_id)

        # cria ou atualiza MigratedFile
        response = issue_proc.migrate_document_files(
            user,
            force_migrate_document_files,
            migration_controller.migrate_issue_files,
        )
        task_exec.add_event({"operation": "migrate_document_files", "response": response})
        task_exec.update_total_status(("Created or updated Migrated file records"), issue_proc_id)

        article_procs = ArticleProc.select_items(
            issue_proc_id=issue_proc_id,
            status_list=None if force_update else status,
            include_id_list=list(reset_article_proc_ids),
        )

        total_processed = 0
        exceptions = {}
        migrated_ids = []
        to_publish_ids = []
        for article_proc in article_procs:
            try:
                # decide com o status atual: migra somente os que precisam;
                # os já migrados (DONE) são apenas publicados
                was_reset = article_proc.id in reset_article_proc_ids
                if (
                    force_update
                    or was_reset
                    or article_proc.needs_migration(status)
                ):
                    # executa get_xml, generate_sps_pkg, cria / atualiza Article
                    article = article_proc.migrate_article(user, force_update)
                    if article:
                        migrated_ids.append(article_proc.id)
                        total_processed += 1
                elif (
                    article_proc.migration_status
                    == tracker_choices.PROGRESS_STATUS_DONE
                ):
                    to_publish_ids.append(article_proc.id)
            except Exception as e:
                exc_type, exc_value, exc_traceback = sys.exc_info()
                exceptions[article_proc.pid] = traceback.format_exc()
                task_exec.add_exception(
                    exceptions[article_proc.pid], item=article_proc.pid
                )
        task_exec.update_total_status(("Created or updated SPS Package and Article records"), issue_proc_id)

        task_exec.total_processed = total_processed
        task_exec.add_number("total_processed", total_processed)
        task_exec.add_number("total_to_publish_only", len(to_publish_ids))
        task_exec.add_number("total_articleprocs", issue_proc.articleproc_set.count())

        task_publish_issue_articles.delay(
            user_id=user_id,
            username=username,
            issue_proc_id=issue_proc_id,
            status=status,
            articleprocs_id_list=migrated_ids + to_publish_ids,
            force_update=force_update,
            migrated_articleprocs_id_list=migrated_ids,
        )
        task_exec.add_event({"operation": "Scheduled articles publication"})
        task_exec.finish()
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        task_exec.finish(exception=e, exc_traceback=exc_traceback)


@celery_app.task(**task_options())
def task_publish_issue_articles(
    self,
    user_id=None,
    username=None,
    issue_proc_id=None,
    status=None,
    articleprocs_id_list=None,
    force_update=False,
    migrated_articleprocs_id_list=None,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Publica artigos de um fascículo e sincroniza o fascículo no site.

    Considera os ``ArticleProc`` de ``articleprocs_id_list`` ou, se não
    informado (publicação avulsa, ``task_publish_articles``), todos os do
    fascículo. Antes, completa ``sps_pkg.collection_pid_v2`` dos artigos
    do fascículo (``ArticleProc.complete_relations``), sem o que não
    seriam selecionados. Para cada ``WebSiteConfiguration`` habilitada da
    coleção, primeiro QA e depois PUBLIC:

    1. Seleciona os artigos a publicar naquele website
       (``ArticleProc.select_items_to_publish``): migrados (DONE), com pid
       v3 e com ``qa_ws_status``/``public_ws_status`` em ``status`` (os de
       ``migrated_articleprocs_id_list``, também os pendentes); no PUBLIC,
       somente os já publicados no QA ou cujo QA não é usado.
    2. Publica cada artigo via ``task_publish_article``
       (chamada síncrona, artigo a artigo).
    3. Agenda (assíncrono) ``task_sync_issue`` para aquele website, para
       que o fascículo seja atualizado no TOC do site.

    Falhas de publicação de artigos individuais são registradas em
    ``task_exec`` e não interrompem o processamento dos demais artigos
    nem dos demais websites.

    Parameters
    ----------
    issue_proc_id : int
        ID do ``IssueProc`` cujos artigos serão publicados.
    status : list, optional
        Lista de status usada para filtrar artigos pendentes de
        publicação; resolvida por ``tracker_choices.get_valid_status``.
    articleprocs_id_list : list[int], optional
        ``ArticleProc`` a considerar; se None, todos os do fascículo.
    force_update : bool, default False
        Se True, ignora o filtro de status (publica mesmo artigos já
        publicados).
    migrated_articleprocs_id_list : list[int], optional
        ``ArticleProc`` migrados nesta execução: são publicados também se
        pendentes (TODO/REPROC), mesmo que não estejam em ``status``
        (ver ``BaseProc.get_status_to_publish``).

    Retomável (ver tracker.execution.resumable): o checkpoint guarda o website em curso
    (``website_id``), os artigos que faltam publicar nele (``pending``) e
    os websites já concluídos (``done_website_ids``). A continuação pula a
    correção de status e o ``complete_relations`` e retoma o website em
    curso; os websites seguintes são selecionados quando chega a vez deles,
    porque o PUBLIC depende do que foi publicado no QA.
    """
    task_exec, resumption = start_resumable(
        self, locals(), item=f"{issue_proc_id}", execution_class=ProcTaskExecution
    )
    with resumption.running():
        user = get_user(user_id, username)
        status = tracker_choices.get_valid_status(status, force_update)

        issue_proc = IssueProc.objects.select_related("collection").get(
            pk=issue_proc_id
        )
        if articleprocs_id_list is None:
            # publicação avulsa (task_publish_articles): artigos do fascículo
            articles = ArticleProc.objects.filter(issue_proc=issue_proc)
        else:
            articles = ArticleProc.objects.filter(id__in=articleprocs_id_list)

        task_exec.item = f"{issue_proc}"
        task_exec.journal_proc_id = issue_proc.journal_proc_id
        task_exec.update_total_status("Start", issue_proc_id)

        collection = issue_proc.collection
        if not resumption.resuming:
            ArticleProc.fix_publication_status(collection)
            task_exec.update_total_status("Updated publication status", issue_proc_id)

            # sem collection_pid_v2, o artigo não é selecionado para publicação
            # (ver select_items_to_publish); na migração já foi completado em
            # task_fix_issue_articles, mas não na publicação avulsa
            task_exec.add_event({
                "operation": "ArticleProc.complete_relations",
                **ArticleProc.complete_relations(user, issue_proc_id_list=[issue_proc_id]),
            })

        # QA antes do PUBLIC: no PUBLIC, somente os já publicados no QA
        # (em ordem decrescente de purpose, "QA" vem antes de "PUBLIC")
        websites = sorted(
            WebSiteConfiguration.objects.filter(
                collection=collection, enabled=True, purpose__in=(QA, PUBLIC)
            ),
            key=attrgetter("purpose"),
            reverse=True,
        )
        done_website_ids = resumption.state.setdefault("done_website_ids", [])
        for website in websites:
            if website.id in done_website_ids:
                continue
            api_data = website.get_data(content_type="article")
            website_kind = website.purpose

            if resumption.state.get("website_id") == website.id:
                # continuação: os artigos que faltavam neste website
                article_ids_to_publish = resumption.state.get("pending") or []
            else:
                article_ids_to_publish = ArticleProc.select_items_to_publish(
                    articles,
                    website_kind,
                    status,
                    migrated_ids=migrated_articleprocs_id_list,
                )
                resumption.state["website_id"] = website.id
            total_to_publish = len(article_ids_to_publish)
            task_exec.total_to_process += total_to_publish

            total_published = 0
            for article_proc_id in resumption.each("pending", article_ids_to_publish):
                with task_exec.recording_errors(
                    item=f"{website_kind} article_proc_id={article_proc_id}"
                ):
                    task_publish_article(
                        user_id=user_id,
                        username=username,
                        website_id=website.id,
                        website_kind=website_kind,
                        article_proc_id=article_proc_id,
                        api_data=api_data,
                        force_update=force_update,
                    )
                    total_published += 1
            task_exec.total_processed += total_published
            task_exec.update_total_status(
                f"Total article published on {website_kind}: "
                f"{total_published}/{total_to_publish}",
                issue_proc_id,
            )

            if resumption.stopped:
                # o website em curso segue na continuação (sem sincronizar
                # o fascículo ainda)
                break

            task_sync_issue.delay(
                user_id=user_id,
                username=username,
                website_kind=website_kind,
                issue_proc_id=issue_proc_id,
                api_data=api_data,
            )
            task_exec.add_event({"operation": f"Scheduled issue synchronization on {website}"})
            done_website_ids.append(website.id)
            resumption.state.pop("website_id", None)
        resumption.finish()


@celery_app.task(bind=True)
def task_sync_issue(
    self,
    user_id=None,
    username=None,
    issue_proc_id=None,
    website_kind=None,
    api_data=None,
):
    """
    Sincroniza a tabela de conteúdo (TOC) de um fascículo no site (QA ou PUBLIC).

    Delega para ``publication.api.issue.sync_issue``, usando ``api_data``
    se fornecido ou buscando via ``get_api_data`` caso contrário.
    Chamada de forma assíncrona por ``task_publish_issue_articles`` (uma
    vez por website habilitado) após a publicação dos artigos do
    fascículo, para garantir que o TOC reflita os artigos recém-publicados.

    Parameters
    ----------
    issue_proc_id : int
        ID do ``IssueProc`` cujo fascículo será sincronizado.
    website_kind : str
        ``QA`` ou ``PUBLIC``.
    api_data : dict, optional
        Dados de API pré-carregados; se omitido, obtidos via
        ``get_api_data(issue_proc.collection, "issue", website_kind)``.
    """
    try:
        user = get_user(user_id, username)
        issue_proc = IssueProc.objects.get(id=issue_proc_id)
        event = issue_proc.start(user, f"proc.tasks.task_sync_issue {website_kind}")
        if not api_data:
            api_data = get_api_data(issue_proc.collection, "issue", website_kind)
        response = sync_issue(issue_proc, api_data)
        event.finish(user=user, completed=True, detail=response)
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        try:
            event.finish(
                user=user,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
            )
        except Exception:
            UnexpectedEvent.create(
                item=f"{issue_proc_id}",
                action="proc.tasks.task_sync_issue",
                e=e,
                exc_traceback=exc_traceback,
                detail={
                    "task": "proc.tasks.task_sync_issue",
                    "user_id": user_id,
                    "username": username,
                    "website_kind": website_kind,
                    "issue_proc_id": issue_proc_id,
                },
            )


@celery_app.task(**task_options())
def task_publish_articles(
    self,
    user_id=None,
    username=None,
    collection_acron=None,
    journal_acron=None,
    issue_folder=None,
    publication_year=None,
    issue_proc_id=None,
    force_update=False,
    status=None,
    verify=False,
    timeout=None,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Publicação avulsa de artigos (sem etapa de migração).

    Ponto de entrada independente do fluxo de migração: normaliza o
    status de publicação das coleções selecionadas
    (``ArticleProc.fix_publication_status``), seleciona ``IssueProc`` via
    ``IssueProc.select_items`` conforme os filtros fornecidos e agenda
    (assíncrono) ``task_publish_issue_articles`` para cada fascículo,
    reaproveitando artigos e pacotes SPS já migrados.

    Parameters
    ----------
    collection_acron / journal_acron : str, optional
        Filtram a coleção/periódico a processar.
    issue_folder / publication_year : str / int, optional
        Filtram fascículo(s) específico(s).
    issue_proc_id : int, optional
        Restringe a um único ``IssueProc``.
    status : list, optional
        Repassado a ``task_publish_issue_articles`` para filtrar artigos
        pendentes de publicação.
    force_update : bool, default False
        Repassado a ``task_publish_issue_articles``.
    verify : bool, optional
        Recebido mas não utilizado no corpo atual desta task.
    timeout : int, optional
        Recebido mas não utilizado no corpo atual desta task.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os fascículos ainda
    não agendados (``pending``); a continuação pula a correção de status e
    a seleção.
    """
    task_exec, resumption = start_resumable(
        self,
        locals(),
        item=f"{collection_acron}-{journal_acron}-{issue_folder}-{publication_year}",
    )
    with resumption.running():
        issue_proc_ids = resumption.pending(
            select_issues_to_publish_articles,
            collection_acron,
            journal_acron,
            issue_folder,
            publication_year,
            issue_proc_id,
        )
        for item_id in resumption.each("pending", issue_proc_ids):
            task_publish_issue_articles.delay(
                user_id=user_id,
                username=username,
                issue_proc_id=item_id,
                status=status,
                force_update=force_update,
            )
            task_exec.total_processed += 1
        task_exec.add_event({
            "operation": f"Scheduled article publication of {task_exec.total_processed} issues"
        })
        resumption.finish()


@celery_app.task(bind=True)
def task_publish_article(
    self,
    user_id=None,
    username=None,
    website_kind=None,
    website_id=None,
    article_proc_id=None,
    api_data=None,
    force_update=None,
    timeout=None,
):
    """
    Publica um artigo individual no site QA ou PUBLIC.

    Delega para ``article_proc.publish`` (que chama
    ``publication.api.document.publish_article`` e atualiza
    ``qa_ws_status``/``public_ws_status`` conforme o resultado). Se a
    publicação for concluída com sucesso, agenda (assíncrono)
    ``task_check_article_webpages`` para verificar a disponibilidade da
    página recém-publicada.

    Note
    ----
    Executada de forma síncrona por ``task_publish_issue_articles``
    (chamada direta, não ``.delay``), artigo a artigo.

    Parameters
    ----------
    website_kind : str
        ``QA`` ou ``PUBLIC``.
    website_id : int, optional
        ID da ``WebSiteConfiguration`` correspondente; apenas informativo
        (não é usado para consulta nesta task).
    article_proc_id : int
        ID do ``ArticleProc`` a publicar.
    api_data : dict, optional
        Dados de API usados por ``publish_article``.
    force_update : bool, optional
        Se True, republica mesmo que já esteja marcado como publicado.
    timeout : int, optional
        Recebido e repassado a ``task_check_article_webpages``.
    """
    user = None
    detail = {"published": False, "available": False}
    article_proc = None
    event = None

    try:
        user = get_user(user_id, username)
        article_proc = ArticleProc.objects.get(pk=article_proc_id)
        event = article_proc.start(
            user, "publish article / check availability"
        )

        response = article_proc.publish(
            user,
            publish_article,
            content_type="article",
            website_kind=website_kind,
            api_data=api_data,
            force_update=force_update,
        )
        detail["published"] = response.get("completed")
        detail["available"] = False

        if response.get("completed"):
            task_check_article_webpages.delay(
                user_id=user_id,
                username=username,
                collection_id=article_proc.collection.id,
                website_kind=website_kind,
                article_id=article_proc.article.id,
                timeout=timeout,
                force_update=force_update,
                article_proc_id=article_proc_id,
            )

        event.finish(user, detail=detail, completed=True)

    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        try:
            if event and user:
                event.finish(
                    user,
                    exc_traceback=exc_traceback,
                    exception=e,
                    detail=detail,
                )
            else:
                raise e
        except Exception:
            UnexpectedEvent.create(
                e=e,
                exc_traceback=exc_traceback,
                detail={
                    "task": "proc.task.publish_article",
                    "user_id": user_id,
                    "username": username,
                    "website_kind": website_kind,
                    "pid": article_proc.pid if article_proc else None,
                    "article_proc_id": article_proc_id,
                },
            )


############################################
# UTILITIES
############################################


@celery_app.task(bind=True)
def task_fetch_and_create_journal(
    self,
    user_id,
    username,
    collection_acron=None,
    issn_electronic=None,
    issn_print=None,
    force_update=None,
):
    """
    Busca dados de periódico na Core API e cria/atualiza o registro local.

    Utilizado para manter ``Journal`` sincronizado com a Core após migração
    ou quando ``journal.core_synchronized`` é False.
    """
    task_params = {
        "task": "proc.tasks.task_fetch_and_create_journal",
        "user_id": user_id,
        "username": username,
        "collection_acron": collection_acron,
        "issn_electronic": issn_electronic,
        "issn_print": issn_print,
        "force_update": force_update,
    }
    task_exec = TaskExecution(
        name="proc.tasks.task_fetch_and_create_journal",
        item=f"{collection_acron}-{issn_electronic or ''}-{issn_print or ''}",
        params=task_params,
    )
    try:
        user = get_user(user_id=user_id, username=username)
        fetch_and_create_journal(
            user,
            collection_acron=collection_acron,
            issn_electronic=issn_electronic,
            issn_print=issn_print,
            force_update=force_update,
        )
        task_exec.finish()
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        task_exec.finish(exception=e, exc_traceback=exc_traceback)


@celery_app.task(bind=True)
def task_fix_issue_articles(
    self,
    issue_proc_id,
    username=None,
    user_id=None,
    timeout=None,
    public_api_data=None,
    delete_article_which_is_duplicated=False,
    delete_article_which_sps_pkg_is_missing=False,
    delete_sps_pkg_which_is_duplicated=False,
    delete_sps_pkg_which_ppx_is_missing=False,
    delete_article_procs_which_sps_pkg_is_missing=False,
    delete_article_procs_which_is_duplicated=False,
):
    """
    Corrige e remove artigos duplicados/inconsistentes de um fascículo.

    Executa, para o fascículo associado ao ``IssueProc`` informado:
    1. ``ArticleProc.complete_relations``, que completa o vínculo
       ``sps_pkg.collection_pid_v2`` dos ArticleProc do fascículo ainda sem PidProviderXML
       associado.
    2. ``Article.exclude_invalid_records``, que remove registros de Article
       inválidos ou duplicados.

    Chamada automaticamente por ``task_migrate_and_publish_articles_by_journal``
    antes de iniciar a migração dos artigos do fascículo.

    A etapa de exclusão (passo 2) é destrutiva: ela apaga definitivamente
    ``SPSPkg``/``Article`` cujo vínculo com ``PidProviderXML`` não pôde ser
    resolvido. Se a reconciliação do passo 1 (``ArticleProc.complete_relations``)
    reportar falhas (``response["failures"]``), isso pode significar apenas uma
    falha temporária (PID Provider fora do ar, ZIP inacessível, etc.) e não que
    o registro é de fato inválido. Por isso, quando há falhas na reconciliação,
    a exclusão só é executada se ``delete_article_which_sps_pkg_is_missing=True``; caso
    contrário, os ``ArticleProc`` correspondentes aos pacotes que falharam são
    marcados com ``migration_status=PROGRESS_STATUS_BLOCKED`` para revisão
    manual, e a etapa de exclusão é pulada. O usuário pode então investigar e,
    se confirmar que os registros são realmente inválidos, executar a task
    novamente com ``delete_article_which_sps_pkg_is_missing=True``.

    Parameters
    ----------
    issue_proc_id : int
        ID do IssueProc cujo fascículo será processado.
    username : str, optional
        Nome do usuário que executa a tarefa (alternativa a user_id).
    user_id : int, optional
        ID do usuário que executa a tarefa (alternativa a username).
    timeout : int, optional
        Tempo limite passado para Article.exclude_invalid_records.
    public_api_data : dict, optional
        Não utilizado atualmente nesta implementação.
    delete_article_which_sps_pkg_is_missing : bool, optional
        Se True, executa a exclusão de registros inválidos mesmo quando a
        reconciliação (``ArticleProc.complete_relations``) reportou falhas.
        Se False (padrão), nesse caso a exclusão é pulada e os ArticleProc
        afetados são apenas marcados (``migration_status=BLOCKED``) para que
        o usuário decida, mais tarde, solicitar a exclusão.

    Returns
    -------
    list or dict
        Lista de eventos ``{"operation": str, "response": dict}`` executados,
        ou dict com detalhes de exceção em caso de falha.
    """
    try:
        user = get_user(user_id=user_id, username=username)
        issue_proc = IssueProc.objects.select_related("issue").get(
            id=issue_proc_id
        )
        detail = []
        detail.append({
            "params": {
                "delete_article_which_is_duplicated": delete_article_which_is_duplicated,
                "delete_article_which_sps_pkg_is_missing": delete_article_which_sps_pkg_is_missing,
                "delete_sps_pkg_which_ppx_is_missing": delete_sps_pkg_which_ppx_is_missing,
            }
        })
        issue = issue_proc.issue
        # Filtra ArticleProc por issue_proc_id e vincula ArticleProc.sps_pkg
        # ao documento na coleção (collection_pid_v2), consultando o pid
        # provider com sps_pkg.file
        response = ArticleProc.complete_relations(
            user, issue_proc_id_list=[issue_proc_id])
        detail.append({
            "operation": "ArticleProc.complete_relations",
            "response": response,
        })
        if delete_sps_pkg_which_ppx_is_missing or delete_sps_pkg_which_is_duplicated:
            # exclue os SPSPkg cujos ppx is None ou que tem ppx duplicados (mantém 1)
            response = SPSPkg.exclude_invalid_records(
                user, 
                issue_proc.pid,
                delete_sps_pkg_which_ppx_is_missing,
                delete_sps_pkg_which_is_duplicated,
            )
            detail.append({
                "operation": "SPSPkg.exclude_invalid_records",
                "response": response,
            })
        if delete_article_which_sps_pkg_is_missing or delete_article_which_is_duplicated:
            # exclue os Article cujos sps_pkg is None ou que tem sps_pkg duplicados (mantém 1)
            response = Article.exclude_invalid_records(
                user,
                issue,
                delete_article_which_sps_pkg_is_missing,
                delete_article_which_is_duplicated,
                timeout=timeout,
            )
            detail.append({
                "operation": "Article.exclude_invalid_records",
                "response": response,
            })
        if delete_article_procs_which_sps_pkg_is_missing or delete_article_procs_which_is_duplicated:
            # exclue os ArticleProc cujos sps_pkg is None ou que tem sps_pkg duplicados (mantém 1)
            response = ArticleProc.exclude_invalid_records(
                user,
                issue_proc_id,
                delete_article_procs_which_sps_pkg_is_missing,
                delete_article_procs_which_is_duplicated,
            )
            detail.append({
                "operation": "ArticleProc.exclude_invalid_records",
                "response": response,
            })
        return detail
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        return {
            "exc_type": str(exc_type),
            "exc_value": str(exc_value),
            "traceback": traceback.format_exc()
        }


@celery_app.task(bind=True)
def task_remove_duplicate_issues(
    self,
    user_id=None,
    username=None,
    journal_id=None,
):
    """
    Remove Issues duplicados de um periódico (ou de todos).

    Para cada grupo de duplicatas mantém o registro mais recente e
    redireciona os ``Article`` e ``IssueProc`` associados antes de
    apagar os duplicados.
    """
    task_params = {
        "user_id": user_id,
        "username": username,
        "journal_id": journal_id,
    }
    task_exec = TaskExecution(
        name="proc.tasks.task_remove_duplicate_issues",
        item=f"{journal_id or 'all'}",
        params=task_params,
    )
    try:
        user = get_user(user_id, username)
        journal = None
        if journal_id:
            journal = Journal.objects.get(id=journal_id)

        duplicates = Issue.get_duplicates(journal)
        task_exec.total_to_process = duplicates.count()
        for duplicated_issue_data in duplicates.iterator():
            try:
                issues = list(
                    Issue.objects.filter(**duplicated_issue_data).order_by(
                        "-updated"
                    )
                )
                keep = issues[0]
                for issue in issues[1:]:
                    try:
                        Article.objects.filter(issue=issue).update(
                            issue=keep
                        )
                        IssueProc.objects.filter(issue=issue).update(
                            issue=keep
                        )
                        issue.delete()
                    except Exception as e:
                        exc_type, exc_value, exc_traceback = sys.exc_info()
                        task_exec.add_exception(
                            {
                                "duplicated_issue_data": duplicated_issue_data,
                                "issue_id": issue.id,
                                "traceback": traceback.format_exc(),
                            }
                        )
                task_exec.total_processed += 1
            except Exception as e:
                exc_type, exc_value, exc_traceback = sys.exc_info()
                task_exec.add_exception(
                    {
                        "duplicated_issue_data": duplicated_issue_data,
                        "traceback": traceback.format_exc(),
                    }
                )
        task_exec.finish()
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        task_exec.finish(exception=e, exc_traceback=exc_traceback)


############################################
# PID TRACKING (CLASSIC WEBSITE)
############################################


@celery_app.task(bind=True)
def task_track_classic_website_article_pids(
    self,
    username,
    user_id=None,
    collection_acron=None,
    timeout=None,
    force_update=None,
):
    """
    Agenda rastreamento de PIDs do site clássico para cada coleção.

    Itera as coleções e agenda
    ``task_track_classic_website_article_pids_for_collection`` para cada uma.
    """
    task_params = {
        "username": username,
        "collection_acron": collection_acron,
        "timeout": timeout,
        "force_update": force_update,
    }
    task_exec = TaskExecution(
        name="proc.tasks.task_track_classic_website_article_pids",
        item=f"{collection_acron or 'all'}",
        params=task_params,
    )
    try:
        user = get_user(user_id=user_id, username=username)
        for collection in get_collections(collection_acron):
            task_track_classic_website_article_pids_for_collection.delay(
                username=username,
                user_id=user_id,
                collection_acron=collection.acron,
                timeout=timeout,
                force_update=force_update,
            )
        task_exec.finish()
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        task_exec.finish(exception=e, exc_traceback=exc_traceback)


@celery_app.task(**task_options())
def task_track_classic_website_article_pids_for_collection(
    self,
    username,
    user_id=None,
    collection_acron=None,
    timeout=None,
    force_update=None,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Rastreia PIDs do site clássico para uma coleção e agenda verificação.

    Atualiza ``pid_status`` de cada ``ArticleProc`` via
    ``ClassicWebsiteArticlePidTracker.update_pid_status`` e agenda
    ``task_check_migrated_article`` para os artigos que precisam de
    verificação de URL e conteúdo.

    Retomável (ver tracker.execution.resumable): o checkpoint guarda os artigos ainda
    não agendados (``pending``); a continuação pula o ``update_pid_status``
    e a seleção.
    """
    task_exec, resumption = start_resumable(self, locals(), item=collection_acron)
    with resumption.running():
        collection = Collection.objects.get(acron=collection_acron)

        pending = resumption.pending(
            select_articles_to_track,
            task_exec,
            user_id,
            username,
            collection,
            force_update,
        )
        website_kinds = list(
            WebSiteConfiguration.objects.filter(
                collection=collection, enabled=True
            ).values_list("purpose", flat=True)
        )
        for article_proc_id, article_id, collection_id in resumption.each(
            "pending", pending
        ):
            for website_kind in website_kinds:
                task_check_article_webpages.delay(
                    user_id=user_id,
                    username=username,
                    collection_id=collection_id,
                    website_kind=website_kind,
                    article_id=article_id,
                    timeout=timeout,
                    force_update=force_update,
                    article_proc_id=article_proc_id,
                )
            task_exec.total_processed += 1
        resumption.finish()


############################################
# AVAILABILITY CHECKS (3-level model)
############################################


@celery_app.task(bind=True)
def task_check_article_webpages(
    self,
    user_id=None,
    username=None,
    article_id=None,
    collection_id=None,
    website_kind=None,
    collection_acron=None,
    timeout=None,
    force_update=None,
    article_proc_id=None,
):
    """
    Verifica a disponibilidade das páginas web de um artigo e atualiza o pid_status.

    1. Recupera o ``ArticleProc`` pelo id e, a partir dele, o ``Article``.
    2. Garante existência das ``ArticleCollection`` via
       ``article.create_or_update_article_collections``.
    3. Executa a verificação via ``article.check_availability``, filtrada
       por ``collection_id`` e ``website_kind`` (``purpose``).
    4. Consulta o resultado consolidado em
       ``article.available_on_classic_website`` e
       ``article.available_on_public_website``; para cada resposta
       válida (``valid=True``), atualiza ``article_proc.pid_status``
       via ``ArticleProc.set_pid_status``.

    Agendada (assíncrono) por ``task_publish_article`` após publicação
    bem-sucedida, e também por
    ``task_track_classic_website_article_pids_for_collection`` e
    ``task_check_articles_availability`` (verificação avulsa/em lote).

    Parameters
    ----------
    article_id : int, optional
        Não utilizado diretamente no corpo desta task (o artigo é obtido
        via ``article_proc.article``); mantido para compatibilidade e
        para os logs de erro.
    collection_id : int, optional
        Coleção usada para filtrar a verificação em
        ``article.check_availability``.
    website_kind : str, optional
        ``QA``/``PUBLIC``/``CLASSIC``; repassado como ``purpose`` para
        ``article.check_availability``.
    collection_acron : str, optional
        Recebido mas não utilizado no corpo atual desta task.
    timeout : int, optional
        Recebido mas não repassado explicitamente nesta implementação.
    force_update : bool, optional
        Se True, força nova verificação mesmo de páginas já válidas.
    article_proc_id : int
        ID do ``ArticleProc`` cujo artigo será verificado (obrigatório;
        usado para localizar o registro e propagar o resultado).
    """
    try:
        user = get_user(user_id, username)
        event = None
        article_proc = ArticleProc.objects.get(pk=article_proc_id)
        event = article_proc.start(
            user, f"check availability {article_proc.collection} {website_kind}"
        )

        article = article_proc.article
        article.create_or_update_article_collections(user, force_update=force_update)
        collection = article_proc.collection
        data = {}
        article.check_availability(
            user, collection_id=collection_id, purpose=website_kind,
            force_update=force_update, timeout=timeout,
        )
        responses = [
            article.available_on_classic_website(collection),
            article.available_on_public_website(collection),
        ]
        response = responses[-1]

        data["responses"] = responses
        data["availability"] = article.availability

        for response in responses:
            if response.get("valid"):
                article_proc.set_pid_status(user, response.get("new_pid_status"))
    
        event.finish(user, completed=True, detail=data)
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        if event:
            event.finish(user, exception=e, exc_traceback=exc_traceback)
            return
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "proc.tasks.task_check_article_webpages",
                "article_id": article_id,
                "collection_id": collection_id,
                "website_kind": website_kind,
            },
        )


@celery_app.task(bind=True)
def task_check_article_page_availability(
    self,
    user_id=None,
    username=None,
    webpage_id=None,
    article_metadata=None,
    timeout=None,
    force_update=None,
):
    """
    Verifica disponibilidade de uma única ``ArticleWebPage``.

    Chama ``page.check_page`` (que faz a requisição HTTP e atualiza o
    status da página) e propaga o resultado automaticamente:
    ``ArticleWebPage`` → ``ArticleCollection``.

    Parameters
    ----------
    webpage_id : int
        ID da ``ArticleWebPage`` a verificar (obrigatório).
    article_metadata : dict, optional
        Metadados do artigo usados para validar o conteúdo da página.
    timeout : int, optional
        Timeout HTTP em segundos para a requisição.
    force_update : bool, optional
        Se True, re-verifica mesmo se a página já estiver com status
        válido.

    Note
    ----
    Nenhuma outra task deste módulo agenda ou chama
    ``task_check_article_page_availability`` diretamente; se estiver em
    uso, é provavelmente disparada por código de ``ArticleWebPage``/
    ``article.check_availability`` fora deste arquivo.
    """
    try:
        if not webpage_id:
            raise ValueError("webpage_id must be provided")
        user = get_user(user_id, username)
        page = ArticleWebPage.objects.get(id=webpage_id)
        page.check_page(
            user, timeout, article_metadata, force_update
        )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "proc.tasks.task_check_article_page_availability",
                "webpage_id": webpage_id,
            },
        )


@celery_app.task(bind=True)
def task_update_article_proc_availability(
    self,
    user_id=None,
    username=None,
    article_proc_id=None,
    article_collection_id=None,
):
    """
    Callback pós-verificação: atualiza pid_status no ArticleProc.

    Consulta o ``ArticleCollection`` correspondente e, se todas as páginas
    estiverem válidas (``is_available=True``), define ``pid_status`` como
    ``PID_STATUS_PUBLIC_VALID`` via ``ArticleProc.set_pid_status``.

    Note
    ----
    Nenhuma outra task deste módulo agenda ou chama
    ``task_update_article_proc_availability`` diretamente —
    ``task_check_article_webpages`` já atualiza o ``pid_status``
    inline, sem despachar esta task. Confirmar se ela é usada como
    callback de uma chain/chord definida fora deste arquivo antes de
    considerá-la parte do pipeline ativo.
    """
    try:
        user = get_user(user_id, username)
        article_proc = ArticleProc.objects.select_related(
            "collection", "sps_pkg"
        ).get(pk=article_proc_id)

        art_col = ArticleCollection.objects.get(id=article_collection_id)
        if art_col.is_available:
            article_proc.set_pid_status(
                user, migration_choices.PID_STATUS_PUBLIC_VALID
            )

    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "proc.tasks.task_update_article_proc_availability",
                "article_proc_id": article_proc_id,
                "article_collection_id": article_collection_id,
            },
        )


@celery_app.task(**task_options())
def task_check_articles_availability(
    self,
    username,
    user_id=None,
    issn_print=None,
    issn_electronic=None,
    issue_folder=None,
    publication_year=None,
    article_pid_v3=None,
    collection_acron=None,
    timeout=None,
    force_update=None,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Verificação em lote: busca ``ArticleProc`` por filtros e agenda verificação.

    Monta um filtro combinando (AND) ``article_pid_v3``,
    ``publication_year``, ``issue_folder`` e ``collection_acron`` com um
    filtro (OR) por ``issn_print``/``issn_electronic``, e agenda
    (assíncrono) ``task_check_article_webpages`` para cada ``ArticleProc``
    resultante (a criação/atualização da ``ArticleCollection`` é feita
    dentro de ``task_check_article_webpages``, não aqui).

    Parameters
    ----------
    username / user_id : str / int
        Identificação do usuário executor.
    issn_print / issn_electronic : str, optional
        Filtra por ISSN do periódico (OR lógico entre os dois).
    issue_folder / publication_year : str / int, optional
        Filtra por fascículo ou ano de publicação.
    article_pid_v3 : str, optional
        Filtra por artigo específico (via ``sps_pkg__pid_v3``).
    collection_acron : str, optional
        Filtra artigos e restringe a verificação à coleção indicada.
    timeout : int, optional
        Timeout HTTP em segundos passado para cada verificação.
    force_update : bool, optional
        Se True, re-verifica mesmo páginas já válidas.

    A execução fica registrada no ``TaskTracker``
    (``proc.tasks.task_check_articles_availability``). Retomável (ver
    tracker.execution.resumable): o checkpoint guarda os artigos ainda não agendados
    (``pending``); a continuação pula a seleção. ``ArticleProc`` sem
    ``Article`` são ignorados (e contados).
    """
    item = "-".join(
        str(v)
        for v in (collection_acron, issn_print or issn_electronic, issue_folder, publication_year, article_pid_v3)
        if v
    )
    task_exec, resumption = start_resumable(self, locals(), item=item or "all")
    with resumption.running():
        pending = resumption.pending(
            select_articles_to_check,
            task_exec,
            issn_print,
            issn_electronic,
            issue_folder,
            publication_year,
            article_pid_v3,
            collection_acron,
        )
        for article_proc_id, article_id, collection_id in resumption.each(
            "pending", pending
        ):
            task_check_article_webpages.delay(
                user_id=user_id,
                username=username,
                article_proc_id=article_proc_id,
                article_id=article_id,
                collection_id=collection_id,
                timeout=timeout,
                force_update=force_update,
            )
            task_exec.total_processed += 1
        resumption.finish()


############################################
# CLASSIC WEBSITE CHECK (MIGRATION)
############################################


@celery_app.task(bind=True)
def task_check_migrated_article(
    self,
    user_id=None,
    username=None,
    article_proc_id=None,
    timeout=None,
    force_update=None,
):
    """
    Confronta metadados do artigo com as páginas do site clássico e do site público.

    1. Garante as ``ArticleCollection`` do artigo
       (``create_or_update_article_collections``).
    2. Executa a verificação de disponibilidade
       (``article.check_availability``).
    3. Confronta o resultado com o site clássico
       (``article.available_on_classic_website``) e, se válido, atualiza
       ``pid_status`` via ``ArticleProc.set_pid_status``.
    4. Repete a checagem para o site público
       (``article.available_on_public_website``).

    O ``pid_status`` resultante reflete o resultado mais recente da
    verificação (ex.: CLASSIC_MATCHED, CLASSIC_MISMATCHED, CLASSIC_FOUND,
    CLASSIC_NOT_FOUND, ou os equivalentes de disponibilidade pública),
    conforme definido em ``migration_choices``.

    Parameters
    ----------
    article_proc_id : int
        ID do ``ArticleProc`` a verificar (obrigatório).
    timeout : int, optional
        Repassado para ``article.check_availability``.
    force_update : bool, optional
        Se True, força a reconstrução das URLs a partir da
        ``WebSiteConfiguration`` vigente e uma nova verificação mesmo de
        páginas já válidas.
    """
    try:
        user = get_user(user_id, username)
        article_proc = ArticleProc.objects.select_related(
            "collection", "sps_pkg", "issue_proc__journal_proc"
        ).get(pk=article_proc_id)

        article = article_proc.article
        if not article:
            raise ValueError(
                f"ArticleProc {article_proc_id} has no article"
            )
        
        article.create_or_update_article_collections(user, force_update=force_update)
        article.check_availability(user, force_update=force_update, timeout=timeout)

        logging.info("pageslist(article.webpages): {}".format(list(article.webpages)))
        response = article.available_on_classic_website(article_proc.collection)
        if response.get("valid"):
            article_proc.set_pid_status(user, response.get("new_pid_status"))
        logging.info(
            f"Checked classic website for ArticleProc {article_proc_id}: {response}"
        )

        response = article.available_on_public_website(article_proc.collection)
        if response.get("valid"):
            article_proc.set_pid_status(user, response.get("new_pid_status"))
        logging.info(
            f"Checked public website for ArticleProc {article_proc_id}: {response}"
        )

    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "proc.tasks.task_check_migrated_article",
                "article_proc_id": article_proc_id,
            },
        )


# limite próprio da geração (o global, CELERY_TASK_TIME_LIMIT, é curto para
# coleções grandes); ao estourar o "soft", o relatório é marcado com erro
PROBLEM_REPORT_TIME_LIMIT = int(getattr(settings, "PROBLEM_REPORT_TIME_LIMIT", 30 * 60))


@celery_app.task(
    bind=True,
    soft_time_limit=PROBLEM_REPORT_TIME_LIMIT,
    time_limit=PROBLEM_REPORT_TIME_LIMIT + 120,
)
def task_generate_problem_report(
    self,
    user_id=None,
    username=None,
    content_type="articles",
    collection_acron=None,
    collection_acron_list=None,
    journal_acron=None,
    journal_acron_list=None,
    publication_year=None,
    issue_folder=None,
    triggered_by=None,
    wait_until_idle=False,
    quiet_minutes=PROBLEM_REPORT_QUIET_MINUTES,
    max_wait_hours=PROBLEM_REPORT_MAX_WAIT_HOURS,
    first_attempt_at=None,
    problem_report_id=None,
    language=None,
    max_items=None,
    updated_from=None,
    updated_to=None,
):
    """
    Gera um ``ProblemReport`` (planilha para download no admin, em
    Processing > Problem reports) com os itens BLOCKED/PENDING do escopo
    agrupados por categoria de problema e ordenados por frequência.

    Pode ser executada diretamente (ex.: agendada no admin do celery beat)
    ou é agendada automaticamente pelas tasks
    ``task_migrate_and_publish_{journals,issues,articles}``.

    Com ``wait_until_idle=True``, como as subtasks são assíncronas, adia a
    geração enquanto houver itens do escopo em DOING ou atualizados nos
    últimos ``quiet_minutes``, até no máximo ``max_wait_hours``.

    Parameters
    ----------
    content_type : str
        "journals", "issues", "articles" (inclui os fascículos, pois falhas
        em ``docs_status``/``files_status`` impedem artigos) ou "all".

    Sem ``wait_until_idle`` (padrão), gera imediatamente o retrato da
    situação atual dos ``*Proc`` do escopo — é o modo usado pelo botão
    "Gerar relatório" do admin e pelo comando ``generate_problem_report``.

    ``problem_report_id``: registro já criado na solicitação (com status
    exibido no admin). Se foi apagado pelo usuário enquanto aguardava, a
    geração é cancelada. Sem ele, um registro novo é criado.

    ``updated_from`` / ``updated_to``: limitam, antes de tudo, os itens pela
    data de atualização (inclusivas). Nas execuções automáticas,
    ``updated_from`` é o início da execução de migração.

    Analisa todos os itens com status problemático do período, os mais
    recentes primeiro, até ``max_items`` (informado pelo administrador
    conforme a capacidade da máquina; padrão
    ``ProblemReport.DEFAULT_MAX_ITEMS``); se não couber (quantidade, memória
    ou tempo), o relatório sai "pronto (incompleto)" com o que foi
    analisado e a cobertura (ver ``ProblemReport.run``).

    ``language``: idioma do relatório (en, pt, es ou código como "pt-br").
    Se ausente, usa o idioma preferido do usuário no Wagtail ou o padrão do
    sistema (``LANGUAGE_CODE``).
    """
    from datetime import datetime, timedelta

    from django.utils import timezone

    from proc.models import ProblemReport

    item_types = PROBLEM_REPORT_ITEM_TYPES.get(content_type) or PROBLEM_REPORT_ITEM_TYPES["articles"]
    scope = problem_report_scope(
        collection_acron=collection_acron,
        collection_acron_list=collection_acron_list,
        journal_acron=journal_acron,
        journal_acron_list=journal_acron_list,
        publication_year=publication_year,
        issue_folder=issue_folder,
        updated_from=updated_from,
        updated_to=updated_to,
    )
    task_params = {
        "content_type": content_type,
        "scope": scope,
        "triggered_by": triggered_by,
        "wait_until_idle": wait_until_idle,
        "quiet_minutes": quiet_minutes,
        "first_attempt_at": first_attempt_at,
    }
    try:
        if problem_report_id:
            report = ProblemReport.objects.filter(pk=problem_report_id).first()
            if report is None:
                return {"cancelled": True}
        else:
            report = ProblemReport.create_request(
                scope,
                item_types,
                user=get_user(user_id, username),
                task_name=triggered_by,
                status=(
                    ProblemReport.STATUS_WAITING
                    if wait_until_idle
                    else ProblemReport.STATUS_QUEUED
                ),
                language=language,
                max_items=max_items,
            )

        now = timezone.now()
        first_attempt_at = first_attempt_at or now.isoformat()
        if wait_until_idle:
            started = datetime.fromisoformat(first_attempt_at)
            deadline = started + timedelta(hours=max_wait_hours)
            if now < deadline and scope_is_busy(scope, item_types, quiet_minutes):
                task_generate_problem_report.apply_async(
                    kwargs=dict(
                        user_id=user_id,
                        username=username,
                        content_type=content_type,
                        collection_acron_list=scope["collection_acron_list"],
                        journal_acron_list=scope["journal_acron_list"],
                        publication_year=publication_year,
                        issue_folder=issue_folder,
                        updated_from=scope["updated_from"],
                        updated_to=scope["updated_to"],
                        triggered_by=triggered_by,
                        wait_until_idle=True,
                        quiet_minutes=quiet_minutes,
                        max_wait_hours=max_wait_hours,
                        first_attempt_at=first_attempt_at,
                        problem_report_id=report.id,
                    ),
                    countdown=quiet_minutes * 60,
                )
                if report.status != ProblemReport.STATUS_WAITING:
                    report.set_status(ProblemReport.STATUS_WAITING)
                return {"rescheduled": True, "problem_report_id": report.id}

        task_exec = TaskExecution(
            name="proc.tasks.task_generate_problem_report",
            item=ProblemReport.make_scope_label(scope, item_types),
            params=task_params,
        )
        try:
            report.run()
            task_exec.total_to_process = report.total_items
            task_exec.total_processed = report.total_items
            task_exec.finish(
                data={
                    "problem_report_id": report.id,
                    "total_categories": report.total_categories,
                }
            )
            return {"problem_report_id": report.id}
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            task_exec.finish(exception=e, exc_traceback=exc_traceback)
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            action="proc.tasks.task_generate_problem_report",
            item=str(scope),
            e=e,
            exc_traceback=exc_traceback,
            detail=task_params,
        )


@celery_app.task(bind=True)
def task_delete_expired_problem_reports(self, user_id=None, username=None):
    """
    Remove relatórios de problemas vencidos (e seus arquivos) e marca como
    erro os que ficaram "gerando" além do limite de tempo.
    """
    from proc.models import ProblemReport

    return {
        "deleted": ProblemReport.delete_expired(),
        "stale": ProblemReport.mark_stale(),
    }
