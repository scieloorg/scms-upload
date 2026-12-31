"""
Busca de registros de PID (``PidProviderXML``) que parecem ser do mesmo artigo.

São comparados os registros do mesmo fascículo do periódico, inclusive os de
coleções diferentes:

1. Localização: mesma página inicial, elocation-id ou DOI. Só ela não basta,
   porque pode estar errada ou ser comum a mais de um artigo.
2. Dados que distinguem o artigo: títulos, autores, autoria institucional,
   documentos relacionados e corpo do texto.

Resultado de cada par com a mesma localização:

- ``SAME_DATA``: algum dado do artigo também coincide;
- ``TO_CHECK``: não dá para concluir, porque faltam dados (é o caso típico do
  registro excedente) ou porque uns dados coincidem e o título não;
- descartado: os dados existem nos dois e são diferentes, ou seja, são artigos
  diferentes.

Não altera nada: quem decide o que eliminar é a pessoa.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations

from django.db.models import Q

from journal.models import OfficialJournal
from pid_provider.query_params import compare_lists, zero_to_none

SAME_DATA = "same_data"
TO_CHECK = "to_check"

# campos cujos valores (hashes) só podem ser comparados por igualdade
HASH_FIELDS = {
    "z_surnames": "authors",
    "z_collab": "collab",
    "z_links": "related_documents",
    "z_partial_body": "body",
}
MIN_TITLE_SIMILARITY = 0.8
# a comparação é feita durante a requisição: acima disso, é preciso filtrar mais
MAX_RECORDS = 30000
# posição do ano no pid v2: S0103-6564 2009 0003 00003
PID_V2_LENGTH = 23
PID_V2_YEAR = slice(10, 14)

RECORD_FIELDS = (
    "id",
    "v2",
    "issn_print",
    "issn_electronic",
    "pub_year",
    "volume",
    "number",
    "suppl",
    "fpage",
    "fpage_seq",
    "elocation_id",
    "main_doi",
    *HASH_FIELDS,
)


class TooManyRecordsError(Exception):
    """Há registros demais para comparar em uma requisição."""


@dataclass
class DuplicatedGroup:
    """Registros que parecem ser do mesmo artigo e em que eles coincidem."""

    ids: set
    status: str = SAME_DATA
    matched: set = field(default_factory=set)

    @property
    def to_check(self):
        return self.status == TO_CHECK


def get_journal_by_issn(rows):
    """
    ``{issn: periódico}`` dos periódicos dos registros, com o ISSN impresso e o
    eletrônico: o duplicado pode ter só o outro ISSN. O periódico é
    identificado por um dos seus ISSNs.
    """
    pairs = {(row["issn_print"], row["issn_electronic"]) for row in rows}
    issns = {issn for pair in pairs for issn in pair if issn}
    pairs.update(
        OfficialJournal.objects.filter(
            Q(issn_print__in=issns) | Q(issn_electronic__in=issns)
        ).values_list("issn_print", "issn_electronic")
    )
    journal_by_issn = {}
    # primeiro os pares completos, que ligam os dois ISSNs
    for pair in sorted(pairs, key=has_missing_issn):
        found = [issn for issn in pair if issn]
        known = [journal_by_issn[issn] for issn in found if issn in journal_by_issn]
        for issn in found:
            journal_by_issn[issn] = (known or found)[0]
    return journal_by_issn


def has_missing_issn(pair):
    return not all(pair)


def get_rows(records):
    """Os campos da comparação, se a quantidade de registros for aceitável."""
    rows = list(records.order_by().values(*RECORD_FIELDS)[: MAX_RECORDS + 1])
    if len(rows) > MAX_RECORDS:
        raise TooManyRecordsError
    return rows


def get_issue_year(row):
    """O ano do pid v2, porque ``pub_year`` pode ser o do processamento."""
    v2 = row["v2"] or ""
    if len(v2) == PID_V2_LENGTH and v2[PID_V2_YEAR].isdigit():
        return v2[PID_V2_YEAR]
    return row["pub_year"] or ""


def normalize(value):
    """"03" e "3" são o mesmo número de fascículo."""
    return (zero_to_none(value) or "").strip().lower().lstrip("0")


def get_issue_key(row, journal_by_issn):
    return (
        journal_by_issn.get(row["issn_print"] or row["issn_electronic"]),
        get_issue_year(row),
        normalize(row["volume"]),
        normalize(row["number"]),
        normalize(row["suppl"]),
    )


def get_location_keys(row):
    """Dados de localização do artigo no fascículo, os que ele tem."""
    fpage = zero_to_none(row["fpage"])
    values = {
        "fpage": fpage and (fpage.lower(), zero_to_none(row["fpage_seq"])),
        "elocation_id": (row["elocation_id"] or "").strip().lower(),
        "doi": (row["main_doi"] or "").strip().lower(),
    }
    return [(name, value) for name, value in values.items() if value]


def get_pairs_with_same_location(rows):
    """``{(id, id): {"fpage", "doi"...}}`` dos registros de um fascículo."""
    ids_by_location = defaultdict(list)
    for row in rows:
        for key in get_location_keys(row):
            ids_by_location[key].append(row["id"])
    pairs = defaultdict(set)
    for (name, _value), ids in ids_by_location.items():
        for pair in combinations(sorted(ids), 2):
            pairs[pair].add(name)
    return pairs


def compare_titles(titles_1, titles_2):
    """True, False ou None, se um dos registros não tem título."""
    titles_1 = [title.lower() for title in titles_1 or [] if title]
    titles_2 = [title.lower() for title in titles_2 or [] if title]
    if not titles_1 or not titles_2:
        return None
    return compare_lists(titles_1, titles_2) >= MIN_TITLE_SIMILARITY


def compare_data(row_1, row_2, titles_1, titles_2):
    """
    Compara os dados que distinguem o artigo. Retorna o resultado
    (``SAME_DATA``, ``TO_CHECK`` ou None, artigos diferentes) e os dados que
    coincidem.
    """
    comparable = {
        label: row_1[name] == row_2[name]
        for name, label in HASH_FIELDS.items()
        if row_1[name] and row_2[name]
    }
    matched = {label for label, equal in comparable.items() if equal}
    same_titles = compare_titles(titles_1, titles_2)
    if same_titles:
        return SAME_DATA, matched | {"titles"}
    if same_titles is False:
        return (TO_CHECK if matched else None), matched
    # um dos registros não tem título
    if matched:
        return SAME_DATA, matched
    if comparable.get("authors") is False or comparable.get("collab") is False:
        return None, matched
    return TO_CHECK, matched


def join_group(groups_by_id, pair, status, matched):
    """
    Junta o par aos grupos em que um dos registros já está. O grupo com algum
    par a verificar fica a verificar.
    """
    group = DuplicatedGroup(ids=set(pair), status=status, matched=set(matched))
    for record_id in pair:
        other = groups_by_id.get(record_id)
        if other:
            group.ids |= other.ids
            group.matched |= other.matched
            if other.status == TO_CHECK:
                group.status = TO_CHECK
    for record_id in group.ids:
        groups_by_id[record_id] = group


def find_duplicates(selected, records):
    """
    Grupos de registros que parecem ser do mesmo artigo e que têm pelo menos um
    dos registros de ``selected`` (queryset). Os outros são procurados em
    ``records`` (queryset), nos mesmos fascículos, mesmo que não atendam aos
    filtros de ``selected``: o duplicado pode ser de outra coleção, com outro
    acrônimo.

    Levanta ``TooManyRecordsError`` se houver registros demais.
    """
    selected_rows = get_rows(selected)
    selected_ids = {row["id"] for row in selected_rows}
    journal_by_issn = get_journal_by_issn(selected_rows)
    issues = {get_issue_key(row, journal_by_issn) for row in selected_rows}
    issns = list(journal_by_issn)

    rows_by_issue = defaultdict(list)
    for row in get_rows(
        records.filter(Q(issn_print__in=issns) | Q(issn_electronic__in=issns))
    ):
        key = get_issue_key(row, journal_by_issn)
        if key in issues:
            rows_by_issue[key].append(row)

    pairs = {}
    rows_by_id = {}
    for rows in rows_by_issue.values():
        issue_pairs = get_pairs_with_same_location(rows)
        pairs.update(issue_pairs)
        ids = {record_id for pair in issue_pairs for record_id in pair}
        rows_by_id.update({row["id"]: row for row in rows if row["id"] in ids})

    titles = dict(
        records.order_by()
        .filter(id__in=list(rows_by_id))
        .values_list("id", "readable_data__article_titles")
    )
    groups_by_id = {}
    for (id_1, id_2), locations in pairs.items():
        status, matched = compare_data(
            rows_by_id[id_1], rows_by_id[id_2], titles.get(id_1), titles.get(id_2)
        )
        if status:
            join_group(groups_by_id, (id_1, id_2), status, matched | locations)

    # o mesmo grupo está em cada um dos seus ids
    groups = {id(group): group for group in groups_by_id.values()}.values()
    return sorted(
        (group for group in groups if group.ids & selected_ids), key=get_group_order
    )


def get_group_order(group):
    """Primeiro os que têm mais evidência."""
    return (group.status != SAME_DATA, min(group.ids))


def load_records(groups, records):
    """
    Lista dos registros (de ``records``, queryset) dos grupos, um grupo depois
    do outro, cada um com o seu grupo em ``duplicated_group``. Chamar só com os
    grupos da página.
    """
    records_by_id = records.in_bulk(
        [record_id for group in groups for record_id in group.ids]
    )
    loaded = []
    for group in groups:
        for record_id in sorted(group.ids & records_by_id.keys()):
            record = records_by_id[record_id]
            record.duplicated_group = group
            loaded.append(record)
    return loaded
