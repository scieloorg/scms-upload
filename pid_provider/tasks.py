import logging
import sys

from django.contrib.auth import get_user_model

from article.models import ArticleSource
from collection.models import Collection
from config import celery_app
from core.utils.harvesters import OPACHarvester
from pid_provider.models import CollectionPidV2
from pid_provider.provider import PidProvider
from pid_provider.record_union import NO_PAIR, select_ids, unite_with_national_record
from proc.models import ArticleProc
from tracker.execution import start_resumable, task_options
from tracker.models import UnexpectedEvent

User = get_user_model()


def _get_user(request, username=None, user_id=None):
    try:
        return User.objects.get(pk=request.user.id)
    except AttributeError:
        if user_id:
            return User.objects.get(pk=user_id)
        if username:
            return User.objects.get(username=username)


@celery_app.task(bind=True, name="provide_pid_for_file")
def provide_pid_for_file(
    self,
    username=None,
    file_path=None,
    is_published=None,
):
    user = _get_user(self.request, username=username)

    pid_provider = PidProvider()
    for resp in pid_provider.provide_pid_for_xml_zip(
        file_path, user, is_published=is_published
    ):
        logging.info(resp)
    # return response


@celery_app.task(bind=True)
def task_fix_pid_v2(
    self,
    username=None,
    user_id=None,
):
    # somente os ids: evita carregar os objetos
    for article_proc_id in (
        ArticleProc.objects.filter(sps_pkg_id__isnull=False)
        .values_list("id", flat=True)
        .iterator()
    ):
        subtask_fix_pid_v2.apply_async(
            kwargs=dict(
                username=username,
                user_id=user_id,
                article_proc_id=article_proc_id,
            )
        )


@celery_app.task(bind=True)
def subtask_fix_pid_v2(
    self,
    username=None,
    user_id=None,
    article_proc_id=None,
):
    user = _get_user(self.request, username=username, user_id=user_id)
    article_proc = ArticleProc.objects.get(pk=article_proc_id)
    article_proc.fix_pid_v2(user)


@celery_app.task(bind=True)
def task_load_records_from_counter_dict(
    self,
    username=None,
    user_id=None,
    collection_acron=None,
    from_date=None,
    until_date=None,
    limit=None,
    timeout=None,
    force_update=None,
    opac_domain=None,
    stop=None,
    journal_acron=None,
):
    """
    Coleta documentos de uma coleção via endpoint counter_dict do OPAC e
    enfileira task_load_record_from_xml_url para cada documento público.

    Utiliza OPACHarvester para percorrer a API do novo site SciELO. Documentos
    marcados como não públicos (is_public=False) são ignorados.

    Args:
        self: Instância da tarefa Celery.
        username (str, optional): Nome do usuário executando a tarefa.
        user_id (int, optional): ID do usuário executando a tarefa.
        collection_acron (str, optional): Acrônimo da coleção.
            Se None, usa "scl" (Brasil) como padrão.
        from_date (str, optional): Data inicial para coleta (formato ISO).
        until_date (str, optional): Data final para coleta (formato ISO).
        limit (int, optional): Número de documentos por página da API (padrão: 100).
        timeout (int, optional): Timeout em segundos para requisições HTTP (padrão: 5).
        force_update (bool, optional): Força atualização mesmo se o registro
            já existe.
        opac_domain (str, optional): Domínio do OPAC (padrão: "www.scielo.br").
        stop (int, optional): Quantidade máxima de subtarefas disparadas.
            Se None, processa todos os documentos disponíveis.
        journal_acron (str, optional): Acrônimo do periódico usado para
            restringir a coleta (ex: "rsp"). Se omitido, coleta todos os
            periódicos da coleção.

    Side Effects:
        - Dispara task_load_record_from_xml_url para cada documento público.
        - Registra UnexpectedEvent em caso de erro.
    """
    count = 0

    try:
        # Define coleção padrão se não especificada (apenas Brasil)
        if not collection_acron:
            collection_acron = "scl"

        # Cria harvester do OPAC
        harvester = OPACHarvester(
            domain=opac_domain or "www.scielo.br",
            collection_acron=collection_acron,
            from_date=from_date,
            until_date=until_date,
            limit=limit or 100,
            timeout=timeout or 5,
            journal_acron=journal_acron,
        )

        for pid_v3, item in harvester.harvest_documents():
            try:
                document = harvester.format_raw(pid_v3, item)

                url = document.get("url")
                origin_date = document.get("origin_date")
                if not document.get("is_public"):
                    continue

                document_item = document.get("item") or {}

                task_load_record_from_xml_url.delay(
                    username=username,
                    user_id=user_id,
                    collection_acron=collection_acron,
                    pid_v3=pid_v3,
                    xml_url=url,
                    origin_date=origin_date,
                    force_update=force_update,
                    document_item=document_item,
                    source_date=document.get("source_date"),
                )
                count += 1
                if stop and count >= stop:
                    break
            except Exception as e:
                exc_type, exc_value, exc_traceback = sys.exc_info()
                UnexpectedEvent.create(
                    exception=e,
                    exc_traceback=exc_traceback,
                    item=pid_v3,
                    action="task_load_records_from_counter_dict",
                    detail={
                        "task": "task_load_records_from_counter_dict",
                        "collection_acron": collection_acron,
                        "journal_acron": journal_acron,
                        "pid_v3": pid_v3,
                        "stage": "dispatch_document",
                    },
                )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            exception=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "task_load_records_from_counter_dict",
                "collection_acron": collection_acron,
                "journal_acron": journal_acron,
                "from_date": from_date,
                "until_date": until_date,
                "limit": limit,
                "timeout": timeout,
                "force_update": force_update,
            },
        )


@celery_app.task(bind=True)
def task_load_record_from_xml_url(
    self,
    username=None,
    user_id=None,
    collection_acron=None,
    pid_v3=None,
    xml_url=None,
    origin_date=None,
    force_update=None,
    document_item=None,
    source_date=None,
):
    """
    Carrega um registro individual em PidProviderXML a partir de uma URL de XML.

    O XML coletado é guardado em ArticleSource e só é baixado novamente
    quando source_date muda (documento atualizado na fonte) ou quando
    force_update=True. Em seguida o XML é registrado em PidProviderXML.
    Não cria registros de Article.

    Args:
        self: Instância da tarefa Celery.
        username (str, optional): Nome do usuário executando a tarefa.
        user_id (int, optional): ID do usuário executando a tarefa.
        collection_acron (str): Acrônimo da coleção (ex: "scl").
        pid_v3 (str): Identificador PID v3 do documento.
        xml_url (str): URL do XML do documento.
            Ex: "https://www.scielo.br/j/{journal}/a/{pid_v3}/?format=xml"
        origin_date (str, optional): Data de última atualização na fonte
            (YYYY-MM-DD). Usada quando source_date não é informado.
        force_update (bool, optional): Força novo download e reprocessamento
            mesmo se o registro já existe.
        document_item (dict, optional): Dados complementares do documento
            provenientes do OPAC (ex: metadados retornados pelo harvester).
            Guardado em ArticleSource.detail.
        source_date (str, optional): Data e hora de última atualização na
            fonte (ISO 8601), guardada em ArticleSource.source_date.

    Side Effects:
        - Cria ou atualiza ArticleSource (XML, status e detalhes de erro).
        - Cria ou atualiza um registro em PidProviderXML.
        - Registra UnexpectedEvent em caso de erro inesperado.
    """
    try:
        user = _get_user(self.request, username=username, user_id=user_id)
        document_item = document_item or {}

        article_source = ArticleSource.create_or_update(
            user,
            url=xml_url,
            source_date=source_date or origin_date,
            collection=Collection.get(collection_acron),
            pid=document_item.get("pid_v2"),
            force_update=force_update,
            auto_solve_pid_conflict=False,
            is_public=True,
            detail=document_item,
            expected_pid_v3=pid_v3,
        )

        if article_source.status == ArticleSource.StatusChoices.COMPLETED:
            logging.info(
                f"Successfully loaded record {pid_v3} - "
                f"pid_provider_xml={article_source.get_pid_provider_xml_id()}"
            )
        else:
            logging.error(
                f"Error loading record {pid_v3}: {article_source.status} "
                f"{(article_source.detail or {}).get('error_msg')}"
            )

    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            exception=e,
            exc_traceback=exc_traceback,
            item=pid_v3,
            action="task_load_record_from_xml_url",
            detail={
                "task": "task_load_record_from_xml_url",
                "collection_acron": collection_acron,
                "pid_v3": pid_v3,
                "xml_url": xml_url,
                "origin_date": origin_date,
                "source_date": source_date,
                "force_update": force_update,
            },
        )


@celery_app.task(bind=True)
def task_complete_collection_pid_v2_sps_pkg_name(
    self,
    username=None,
    user_id=None,
    force_update=False,
    batch_size=100,
):
    """
    Preenche CollectionPidV2.sps_pkg_name a partir de
    current_version.xml_with_pre.build_sps_pkg_name()

    Divide os registros em lotes processados por subtarefas, para que cada
    uma termine dentro do limite de tempo de tarefa do celery
    """
    user = _get_user(self.request, username=username, user_id=user_id)
    ids = list(
        CollectionPidV2.get_ids_to_complete_sps_pkg_name(force_update=force_update)
    )
    for start in range(0, len(ids), batch_size):
        subtask_complete_collection_pid_v2_sps_pkg_name.apply_async(
            kwargs=dict(
                user_id=user.id,
                ids=ids[start : start + batch_size],
            )
        )
    return {"total": len(ids), "batch_size": batch_size}


@celery_app.task(bind=True)
def subtask_complete_collection_pid_v2_sps_pkg_name(
    self,
    username=None,
    user_id=None,
    ids=None,
):
    user = _get_user(self.request, username=username, user_id=user_id)
    return CollectionPidV2.complete_sps_pkg_name(user, ids)


@celery_app.task(bind=True)
def task_process_article_sources(
    self,
    username=None,
    user_id=None,
    collection_acron=None,
    status_list=None,
    from_date=None,
    until_date=None,
    force_update=None,
    auto_solve_pid_conflict=None,
    stop=None,
):
    """
    Seleciona ArticleSource com XML já guardado e enfileira
    task_process_article_source para cada um, sem consultar a fonte
    (OPAC) novamente.

    Args:
        self: Instância da tarefa Celery.
        username (str, optional): Nome do usuário executando a tarefa.
        user_id (int, optional): ID do usuário executando a tarefa.
        collection_acron (str, optional): Acrônimo da coleção.
        status_list (list, optional): Status a processar. Padrão:
            ArticleSource.STATUS_TO_PROCESS_STORED_XML (pending, reprocess,
            error, xml_error).
        from_date (str, optional): Data inicial (ISO) de atualização do
            ArticleSource.
        until_date (str, optional): Data final (ISO) de atualização do
            ArticleSource.
        force_update (bool, optional): Força o registro em PidProviderXML
            mesmo sem mudanças. Não faz novo download.
        auto_solve_pid_conflict (bool, optional): Resolve conflitos de PID
            automaticamente.
        stop (int, optional): Quantidade máxima de subtarefas disparadas.

    Side Effects:
        - Marca cada ArticleSource selecionado como PROCESSING.
        - Dispara task_process_article_source para cada um.
        - Registra UnexpectedEvent em caso de erro.
    """
    try:
        queryset = ArticleSource.get_with_stored_xml(
            status_list=status_list,
            collection_acron=collection_acron,
            from_date=from_date,
            until_date=until_date,
        )
        ids = queryset.values_list("id", flat=True)
        if stop:
            ids = ids[:stop]

        for article_source_id in ids.iterator():
            # evita que outra execução selecione o mesmo registro
            ArticleSource.objects.filter(pk=article_source_id).update(
                status=ArticleSource.StatusChoices.PROCESSING
            )
            task_process_article_source.delay(
                username=username,
                user_id=user_id,
                article_source_id=article_source_id,
                force_update=force_update,
                auto_solve_pid_conflict=auto_solve_pid_conflict,
            )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            exception=e,
            exc_traceback=exc_traceback,
            action="task_process_article_sources",
            detail={
                "task": "task_process_article_sources",
                "collection_acron": collection_acron,
                "status_list": status_list,
                "from_date": from_date,
                "until_date": until_date,
                "force_update": force_update,
                "stop": stop,
            },
        )


@celery_app.task(bind=True)
def task_process_article_source(
    self,
    username=None,
    user_id=None,
    article_source_id=None,
    force_update=None,
    auto_solve_pid_conflict=None,
):
    """
    Registra em PidProviderXML o XML guardado em um ArticleSource, sem
    consultar a fonte (OPAC) novamente.

    O resultado fica no próprio ArticleSource: status COMPLETED ou de
    erro, com a mensagem em detail.

    Args:
        self: Instância da tarefa Celery.
        username (str, optional): Nome do usuário executando a tarefa.
        user_id (int, optional): ID do usuário executando a tarefa.
        article_source_id (int): ID do ArticleSource.
        force_update (bool, optional): Força o registro em PidProviderXML
            mesmo sem mudanças.
        auto_solve_pid_conflict (bool, optional): Resolve conflitos de PID
            automaticamente.

    Side Effects:
        - Cria ou atualiza um registro em PidProviderXML.
        - Atualiza status e detail do ArticleSource.
        - Registra UnexpectedEvent em caso de erro inesperado.
    """
    try:
        user = _get_user(self.request, username=username, user_id=user_id)
        article_source = ArticleSource.objects.get(pk=article_source_id)
        article_source.process_stored_xml(
            user,
            force_update=force_update,
            auto_solve_pid_conflict=bool(auto_solve_pid_conflict),
        )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            exception=e,
            exc_traceback=exc_traceback,
            item=article_source_id,
            action="task_process_article_source",
            detail={
                "task": "task_process_article_source",
                "article_source_id": article_source_id,
                "force_update": force_update,
            },
        )


@celery_app.task(**task_options())
def task_unite_records_of_same_article(
    self,
    username=None,
    user_id=None,
    collection_acron=None,
    journal_acron=None,
    publication_year=None,
    simulate=True,
    checkpoint=None,
    parent_execution_id=None,
):
    """
    Une os registros de PidProviderXML do mesmo artigo que está em mais de
    uma coleção, mas recebeu PIDs v3 diferentes. Permanece o registro da
    coleção nacional (ver pid_provider.record_union).

    Args:
        self: Instância da tarefa Celery.
        username (str, optional): Nome do usuário executando a tarefa.
        user_id (int, optional): ID do usuário executando a tarefa.
        collection_acron (str, optional): Acrônimo da coleção não nacional
            (ex.: "psi"). Se None, todas.
        journal_acron (str, optional): Acrônimo do periódico nesta coleção
            (ex.: "psicousp"). Se None, todos.
        publication_year (str, optional): Ano do fascículo.
        simulate (bool): Se True (padrão), somente relata o que faria.

    Retomável (ver tracker.execution.resumable): a continuação recebe os
    registros que faltam e os totais (``totals``) até então. Repetir a tarefa
    também não refaz: o registro unido deixa de existir.

    O resultado fica no TaskTracker: totais por resultado (1_summary) e cada
    registro examinado que tem par (3_steps). Cada união é registrada também
    em PidProviderXMLRegistration (evento "united").
    """
    item = "/".join(
        value for value in (collection_acron, journal_acron, publication_year) if value
    )
    task_exec, resumption = start_resumable(self, locals(), item=item or "all")
    with resumption.running():
        user = _get_user(self.request, username=username, user_id=user_id)
        ids = resumption.pending(
            select_ids, collection_acron, journal_acron, publication_year
        )
        task_exec.add_number("simulate", simulate)
        totals = resumption.state.setdefault("totals", {})
        for item_id in resumption.each("pending", ids):
            with task_exec.recording_errors(item=item_id):
                report = unite_with_national_record(user, item_id, simulate)
                outcome = report["outcome"]
                totals[outcome] = totals.get(outcome, 0) + 1
                task_exec.total_processed += 1
                if outcome != NO_PAIR:
                    task_exec.add_event({"operation": outcome, **report})
            task_exec.add_number("outcomes", dict(totals))
        resumption.finish()
