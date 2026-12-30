"""
União de registros do Pid Provider que são do mesmo artigo, presente em mais
de uma coleção, mas têm PIDs v3 diferentes.

Ex.: Psicologia USP
- scl: S0103-65642009000300003, em um PidProviderXML
- psi: S1678-51772009000300003, em outro PidProviderXML

Permanece o registro da coleção nacional, com o seu PID v3; o PID v3 do outro
registro fica como alternativo (OtherPid), e os dados da outra coleção
(CollectionPidV2, XMLVersion, SPSPkg, Article...) passam para o registro que
permanece.

O artigo é procurado por periódico, ano, volume, número, suplemento e página
inicial (ou elocation-id), e não pelo final do pid v2, que pode ser diferente
em cada coleção (2005 n.3 é 20050002 em scl e 20050003 em psi). Além disso,
o conteúdo tem que ser do mesmo artigo (ver query_params.get_best_match).

Cada união é uma transação. Repetir a operação não refaz nem duplica: o
registro unido deixa de existir.
"""

from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Substr
from packtools.sps.pid_provider import xml_sps_adapter

from article.models import Article
from collection.models import Collection
from package.models import SPSPkg
from pid_provider import choices
from pid_provider.models import (
    CollectionPidV2,
    PidProviderXML,
    PidProviderXMLRegistration,
)
from pid_provider.query_params import fix_get_data_to_compare, get_best_match
from proc.models import ArticleProc, JournalProc
from tracker import choices as tracker_choices

# resultados
UNITED = "united"
ALREADY_UNITED = "already_united"
NO_PAIR = "no_pair"
NOT_ENOUGH_DATA = "not_enough_data"
UNREADABLE_XML = "unreadable_xml"
DIFFERENT_CONTENT = "different_content"
AMBIGUOUS = "ambiguous"
UNDEFINED_COLLECTION = "undefined_collection"
COLLECTION_ALREADY_REGISTERED = "collection_already_registered"

# posição do ano no pid v2: S + ISSN (9) + ano (4) + ...
PID_V2_YEAR_START = 10
PID_V2_YEAR_END = 14


class UnionNotAllowedError(Exception):
    """O registro não pode ser unido; ``outcome`` é o motivo"""

    def __init__(self, outcome, **detail):
        super().__init__(outcome)
        self.outcome = outcome
        self.detail = detail


# ── seleção ──


def get_national_collection_ids():
    return list(
        Collection.get_national_journal_collections().values_list("id", flat=True)
    )


def filter_by_collections(queryset, collection_ids):
    return queryset.filter(
        Q(collections__in=collection_ids)
        | Q(collection_pids_v2__collection__in=collection_ids)
    ).distinct()


def exclude_national_collections(queryset, national_ids):
    national = filter_by_collections(PidProviderXML.objects.all(), national_ids)
    # sem ordenação: usado como subconsulta
    return queryset.exclude(id__in=national.order_by().values("id"))


def get_journal_pids(collection_acron, journal_acron):
    items = JournalProc.objects.filter(acron=journal_acron, pid__isnull=False)
    if collection_acron:
        items = items.filter(collection__acron=collection_acron)
    return list(items.values_list("pid", flat=True).distinct())


def select_ids(collection_acron=None, journal_acron=None, publication_year=None):
    """
    Ids dos registros a examinar: os que não são de coleção nacional

    collection_acron e journal_acron são os da coleção não nacional
    (ex.: psi e psicousp)
    """
    collections = Collection.objects.all()
    if collection_acron:
        collections = collections.filter(acron=collection_acron)
    items = filter_by_collections(PidProviderXML.objects.all(), collections)
    items = exclude_national_collections(items, get_national_collection_ids())
    if journal_acron:
        pids = get_journal_pids(collection_acron, journal_acron)
        items = items.filter(Q(issn_print__in=pids) | Q(issn_electronic__in=pids))
    if publication_year:
        items = items.annotate(
            pid_v2_year=Substr("v2", PID_V2_YEAR_START + 1, 4)
        ).filter(pid_v2_year=publication_year)
    return list(items.order_by("id").values_list("id", flat=True))


# ── identificação do par ──


def get_issue_year(item):
    """
    Ano do fascículo, contido no pid v2: pub_year pode ser o do
    processamento, em registros feitos a partir de XML sem o ano do fascículo
    """
    if item.v2 and len(item.v2) == 23:
        return item.v2[PID_V2_YEAR_START:PID_V2_YEAR_END]
    return item.pub_year


def get_items_in_same_place(item):
    """
    Demais registros no mesmo periódico, ano, volume, número, suplemento e
    página inicial (ou elocation-id)
    """
    issns = [issn for issn in (item.issn_electronic, item.issn_print) if issn]
    if (
        not issns
        or not (item.volume or item.number)
        or not (item.fpage or item.elocation_id)
    ):
        raise UnionNotAllowedError(NOT_ENOUGH_DATA)
    candidates = PidProviderXML.objects.filter(
        Q(issn_electronic__in=issns) | Q(issn_print__in=issns),
        volume=item.volume,
        number=item.number,
        suppl=item.suppl,
        fpage=item.fpage,
        elocation_id=item.elocation_id,
    ).exclude(id=item.id)
    year = get_issue_year(item)
    return [candidate for candidate in candidates if get_issue_year(candidate) == year]


def get_national_item(item):
    """
    Registro da coleção nacional que é do mesmo artigo

    Levanta UnionNotAllowedError se não há um único registro com o mesmo
    conteúdo
    """
    ids = [candidate.id for candidate in get_items_in_same_place(item)]
    in_same_place = PidProviderXML.objects.filter(id__in=ids)
    national_ids = get_national_collection_ids()
    candidates = list(filter_by_collections(in_same_place, national_ids))
    if not candidates:
        raise UnionNotAllowedError(NO_PAIR)

    # dois registros da mesma coleção não nacional no mesmo lugar: não dá
    # para saber qual é o do artigo
    others = filter_by_collections(
        exclude_national_collections(in_same_place, national_ids),
        get_collection_ids(item),
    )
    if others:
        raise UnionNotAllowedError(
            AMBIGUOUS, candidates=[str(other) for other in others]
        )

    version = item.get_current_version()
    xml_with_pre = version and version.xml_with_pre
    if not xml_with_pre:
        raise UnionNotAllowedError(UNREADABLE_XML)
    xml_adapter = xml_sps_adapter.PidProviderXMLAdapter(xml_with_pre)
    result = get_best_match(
        candidates, fix_get_data_to_compare(xml_adapter), xml_with_pre
    )
    names = [str(candidate) for candidate in candidates]
    if not result.get("registered"):
        raise UnionNotAllowedError(DIFFERENT_CONTENT, candidates=names)
    if result.get("multiple_matched") or result.get("matched"):
        raise UnionNotAllowedError(AMBIGUOUS, candidates=names)
    return result["registered"]


def get_collection_ids(item):
    ids = set(item.collections.values_list("id", flat=True))
    ids.update(
        item.collection_pids_v2.filter(collection__isnull=False).values_list(
            "collection_id", flat=True
        )
    )
    return ids


# ── união ──


def complete_collection_pid_v2(user, item):
    """
    Cria o registro por coleção (CollectionPidV2) do documento registrado
    antes de sua existência, para não perder a versão nem o pid v2
    """
    if item.collection_pids_v2.exists():
        return
    collections = list(item.collections.all()[:2])
    if len(collections) != 1:
        raise UnionNotAllowedError(UNDEFINED_COLLECTION, record=str(item))
    version = item.current_version
    CollectionPidV2.create(
        user,
        item,
        collections[0],
        item.v2,
        journal_acron=version and version.xml_with_pre.journal_acron,
        current_version=version,
    )


def check_collections(kept, removed):
    """Cada coleção tem um único pid v2 por documento"""
    repeated = kept.collection_pids_v2.filter(
        collection__in=get_collection_ids(removed)
    )
    if repeated.exists():
        raise UnionNotAllowedError(
            COLLECTION_ALREADY_REGISTERED,
            kept=str(kept),
            pids_v2=list(repeated.values_list("pid_v2", flat=True)),
        )


def move_related_objects(kept, removed):
    """
    Passa para o registro que permanece os objetos vinculados ao outro.
    Retorna o total de cada modelo.
    """
    total = {}
    for relation in PidProviderXML._meta.related_objects:
        if relation.many_to_many:
            continue
        field_name = relation.field.name
        manager = relation.related_model._default_manager
        if relation.field.unique and manager.filter(**{field_name: kept}).exists():
            # ex.: FixPidV2, um por documento
            continue
        updated = manager.filter(**{field_name: removed}).update(**{field_name: kept})
        if updated:
            total[relation.related_model.__name__] = updated
    return total


def update_pid_v3(kept, pid_v3):
    """
    Troca o PID v3 dos pacotes e artigos do registro unido

    Artigo sem vínculo com a coleção (legado) não é alterado, pois só pode
    haver um deles por PID v3; o vínculo é completado por
    article.tasks.task_complete_collection_pid_v2
    """
    if not pid_v3 or pid_v3 == kept.v3:
        return
    SPSPkg.objects.filter(ppx=kept, pid_v3=pid_v3).update(pid_v3=kept.v3)
    Article.objects.filter(
        pp_xml=kept, pid_v3=pid_v3, collection_pid_v2__isnull=False
    ).update(pid_v3=kept.v3)


def mark_article_procs_to_reprocess(user, kept, collection_ids):
    """
    Marca para reprocessamento os artigos das coleções do registro unido: o
    XML e o pacote ainda têm o PID v3 anterior
    """
    items = ArticleProc.objects.filter(
        sps_pkg__ppx=kept, collection__in=collection_ids
    )
    total = 0
    for item in items:
        item.updated_by = user
        item.xml_status = tracker_choices.PROGRESS_STATUS_REPROC
        item.propagate_reproc_or_todo_status()
        total += 1
    return total


def unite(user, kept, removed):
    """
    Une dois registros do mesmo artigo; retorna o que mudou
    """
    for item in (kept, removed):
        complete_collection_pid_v2(user, item)
    check_collections(kept, removed)

    collection_ids = get_collection_ids(removed)
    detail = {
        "kept": {"v3": kept.v3, "v2": kept.v2, "pkg_name": kept.pkg_name},
        "removed": removed.data,
    }
    version = removed.get_current_version()

    detail["moved"] = move_related_objects(kept, removed)
    kept.collections.add(*collection_ids)
    for pid_type, pid, kept_pid in (
        ("pid_v3", removed.v3, kept.v3),
        ("aop_pid", removed.aop_pid, kept.aop_pid),
    ):
        if pid and pid != kept_pid:
            kept.add_other_pid(user, pid_type, pid, version)
    update_pid_v3(kept, removed.v3)
    detail["to_reprocess"] = mark_article_procs_to_reprocess(
        user, kept, collection_ids
    )

    # sem a cópia em memória dos objetos que passaram para o outro registro
    PidProviderXML.objects.get(id=removed.id).delete()

    kept.proc_status = choices.PPXML_STATUS_DEDUPLICATED
    kept.other_pid_count = kept.other_pid.count()
    kept.updated_by = user
    kept.save()
    PidProviderXMLRegistration.record(
        user=user,
        event_status=PidProviderXMLRegistration.EVENT_UNITED,
        pid_provider_xml=kept,
        detail=detail,
    )
    return detail


def get_report(outcome, item=None, kept=None, detail=None):
    report = {"outcome": outcome}
    if item:
        report.update({"pid_v2": item.v2, "pid_v3": item.v3})
    if kept:
        report.update({"kept_pid_v2": kept.v2, "kept_pid_v3": kept.v3})
    report.update(detail or {})
    return report


def unite_with_national_record(user, item_id, simulate=True):
    """
    Une o registro ao da coleção nacional que é do mesmo artigo

    simulate: faz a mesma operação e a desfaz, para o relatório mostrar
    exatamente o que aconteceria

    Retorna dict com outcome e os dados dos registros
    """
    with transaction.atomic():
        item = PidProviderXML.objects.filter(id=item_id).first()
        if not item:
            return get_report(ALREADY_UNITED)
        try:
            with transaction.atomic():
                kept = get_national_item(item)
                locked = list(
                    PidProviderXML.objects.select_for_update(of=("self",))
                    .filter(id__in=[item.id, kept.id])
                    .order_by("id")
                )
                if len(locked) != 2:
                    # outra execução uniu o registro neste intervalo
                    return get_report(ALREADY_UNITED)
                items = {locked_item.id: locked_item for locked_item in locked}
                kept, item = items[kept.id], items[item.id]
                result = unite(user, kept, item)
            report = get_report(
                UNITED,
                item,
                kept,
                {"moved": result["moved"], "to_reprocess": result["to_reprocess"]},
            )
        except UnionNotAllowedError as e:
            report = get_report(e.outcome, item, detail=e.detail)
        if simulate:
            transaction.set_rollback(True)
        return report
