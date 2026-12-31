"""
Eliminação de registros de PID (``PidProviderXML``) indesejáveis, com tudo o
que está ligado a eles, e despublicação dos artigos.

Caso típico: por falta de dados essenciais, o documento não foi reconhecido
como o já registrado e recebeu outro PID v3.

O que é apagado de cada registro:

- PIDs alternativos, PIDs v2 por coleção, versões do XML e correções de PID v2
  (``PidProviderXML.delete_queryset``);
- pacotes SPS, artigos (e o que depende deles) e processos de migração. Se
  ficassem, o PID v3 eliminado voltaria no reprocessamento, porque está no
  pacote e no XML processado.

O que é mantido, sem o vínculo: o histórico de registros
(``PidProviderXMLRegistration``), os pacotes recebidos por upload
(``upload.Package``), os dados migrados do site clássico e os arquivos.

Cada eliminação fica registrada em ``PidV3Elimination``, de onde sai o comando
que elimina o PID v3 também no Core (ver ``pid_provider.core_elimination``).
"""

from django.db import transaction
from django.db.models import Q

from article.models import Article, ArticleSource
from collection.models import WebSiteConfiguration
from package.models import SPSPkg
from pid_provider.models import PidProviderXML, PidV3Elimination
from proc.models import ArticleProc, IssueProc
from publication.api.issue import sync_issue_on_website
from publication.models import ArticleAvailability


def belongs_to(record, link_field):
    """
    Condição para selecionar os itens de ``record``: pelo vínculo direto
    (``link_field``) ou, na falta dele (dados legados), pelo documento na
    coleção ou pelo pid v3, se nenhum outro registro tem o mesmo pid v3.
    """
    not_linked = Q(**{f"{link_field}__isnull": True})
    query = Q(**{link_field: record})
    query |= not_linked & Q(collection_pid_v2__pid_provider_xml=record)
    if (
        record.v3
        and not PidProviderXML.objects.filter(v3=record.v3)
        .exclude(pk=record.pk)
        .exists()
    ):
        query |= not_linked & Q(collection_pid_v2__isnull=True, pid_v3=record.v3)
    return query


def get_articles(record):
    return Article.objects.filter(belongs_to(record, "pp_xml"))


def get_sps_pkgs(record):
    return SPSPkg.objects.filter(belongs_to(record, "ppx"))


def get_issue_proc_ids(article):
    """
    Fascículos a sincronizar para despublicar ``article``: o da coleção do
    artigo ou, se o artigo não tem coleção (dado legado), os de todas.
    """
    if not article.issue_id:
        return []
    issue_procs = IssueProc.objects.filter(issue_id=article.issue_id)
    if article.collection_pid_v2 and article.collection_pid_v2.collection_id:
        issue_procs = issue_procs.filter(
            collection_id=article.collection_pid_v2.collection_id
        )
    return list(issue_procs.order_by("id").values_list("id", flat=True))


def describe(record, articles):
    """Identificação do registro, que fica na auditoria após a eliminação."""
    return {
        "pid_provider_xml_id": record.id,
        "pkg_name": record.pkg_name,
        "v3": record.v3,
        "v2": record.v2,
        "collections": record.collection_list,
        "collection_pids_v2": list(
            record.collection_pids_v2.values_list("collection__acron", "pid_v2")
        ),
        "main_doi": record.main_doi,
        "registered_in_core": record.registered_in_core,
        "articles": list(articles.values_list("id", "pid_v3", "pid_v2")),
    }


def delete_with_related_items(record):
    """
    Apaga ``record`` e tudo o que está ligado a ele, do mais dependente para o
    menos dependente. Retorna os totais de artigos, pacotes e processos.
    """
    # ids: os vínculos usados na seleção são apagados ao longo da eliminação
    articles = Article.objects.filter(
        id__in=list(get_articles(record).values_list("id", flat=True))
    )
    sps_pkgs = SPSPkg.objects.filter(
        id__in=list(get_sps_pkgs(record).values_list("id", flat=True))
    )
    article_procs = ArticleProc.objects.filter(
        id__in=list(
            ArticleProc.objects.filter(sps_pkg__in=sps_pkgs).values_list(
                "id", flat=True
            )
        )
    )
    totals = {
        "total_articles": articles.count(),
        "total_sps_pkgs": sps_pkgs.count(),
        "total_article_procs": article_procs.count(),
    }
    ArticleAvailability.objects.filter(article__in=articles).delete()
    Article.delete_related_items(articles)
    ArticleSource.objects.filter(pid_provider_xml=record).delete()
    ArticleProc.delete_queryset(article_procs)
    SPSPkg.delete_related_items(sps_pkgs)
    PidProviderXML.delete_queryset(PidProviderXML.objects.filter(pk=record.pk))
    return totals


def keep_issues_to_sync(articles, resumption):
    """
    Acrescenta ao checkpoint os fascículos de ``articles``. Retorna os pids v3
    dos artigos sem fascículo, que não serão despublicados pela sincronização.
    """
    issue_proc_ids = resumption.state.setdefault("issue_proc_ids", [])
    without_issue = []
    for article in articles:
        ids = get_issue_proc_ids(article)
        if not ids:
            without_issue.append(article.pid_v3)
        issue_proc_ids.extend(item for item in ids if item not in issue_proc_ids)
    resumption.save()
    return without_issue


def eliminate_record(record_id, user, task_exec, resumption):
    """
    Elimina um registro por inteiro ou, se houver erro, não altera nada. A
    auditoria é gravada na mesma transação.

    Os fascículos a sincronizar são gravados no checkpoint antes da eliminação,
    porque depois dela não há como saber quais são.
    """
    record = PidProviderXML.objects.filter(pk=record_id).first()
    if not record:
        task_exec.add_event(
            {"operation": "Already eliminated", "pid_provider_xml_id": record_id}
        )
        return

    articles = get_articles(record)
    description = describe(record, articles)
    not_unpublishable = keep_issues_to_sync(articles, resumption)

    with transaction.atomic():
        description.update(delete_with_related_items(record))
        PidV3Elimination.record(user, record, description)
    task_exec.add_event({"operation": "Eliminated", **description})
    for pid_v3 in not_unpublishable:
        task_exec.add_exception(
            "Article eliminated, but its issue was not found: "
            "check whether it is still on the website",
            item=pid_v3,
        )


def unpublish_articles(issue_proc_id, task_exec):
    """
    Sincroniza o fascículo em cada site habilitado da coleção, que exclui os
    artigos eliminados. O erro em um site não impede os demais.
    """
    issue_proc = IssueProc.objects.select_related("issue", "collection").get(
        pk=issue_proc_id
    )
    websites = WebSiteConfiguration.objects.filter(
        collection=issue_proc.collection, enabled=True
    )
    if not websites:
        task_exec.add_event(
            {
                "operation": "No enabled website to synchronize",
                "issue": str(issue_proc),
            }
        )
    for website in websites:
        with task_exec.recording_errors(item=f"{website.purpose} {issue_proc}"):
            task_exec.add_event(
                {
                    "operation": f"Issue synchronized on {website.purpose}",
                    "issue": str(issue_proc),
                    "issue_proc_id": issue_proc_id,
                    "removed_articles": sync_issue_on_website(issue_proc, website),
                }
            )
