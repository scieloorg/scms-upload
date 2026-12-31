"""
Limites de um lote de eliminação de registros de PID.

A eliminação não pode ser desfeita: um lote pequeno, de um só periódico, é
possível de conferir antes de confirmar e limita o efeito de uma seleção errada.
"""

from pid_provider.duplicates import get_issue_key, get_journal_by_issn, get_rows

MAX_JOURNALS = 1
MAX_ISSUES = 10
# é também o tamanho da página da listagem em que os registros são selecionados
MAX_RECORDS = 50


def exceeds_limits(records):
    """True se ``records`` (queryset) passa de algum dos limites do lote."""
    if records.count() > MAX_RECORDS:
        return True
    rows = get_rows(records)
    journal_by_issn = get_journal_by_issn(rows)
    journals = set()
    issues = set()
    for row in rows:
        journal, *issue = get_issue_key(row, journal_by_issn)
        # sem ISSN, não há como saber se é o mesmo periódico dos demais
        journal = journal or f"unknown journal of {row['id']}"
        journals.add(journal)
        issues.add((journal, *issue))
    return len(journals) > MAX_JOURNALS or len(issues) > MAX_ISSUES
