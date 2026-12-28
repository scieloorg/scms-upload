class ArticleProcUpdateError(Exception): ...


class JournalProcUpdateError(Exception): ...


class IssueProcUpdateError(Exception): ...
"""
Exceções customizadas do módulo proc.
"""


class ProcBaseException(Exception):
    """Exceção base para o módulo proc."""

    pass


# Exceções compartilhadas que podem ser usadas por múltiplos módulos
class UnableToCreateIssueProcsError(ProcBaseException):
    """Erro ao criar IssueProcs."""

    pass


class IssuePidNotFoundError(ProcBaseException):
    """
    O PID do fascículo não foi informado pelo core.

    O Upload não monta o PID do fascículo: ele é obtido do core
    (legacy_issue da API de fascículos).
    """

    def __init__(self, issue, collection_acron_list):
        self.issue = issue
        self.collection_acron_list = collection_acron_list
        super().__init__(
            f"Issue PID not found in core for {issue} (collections: {collection_acron_list})"
        )


class IssuePidMismatchError(ProcBaseException):
    """
    PID do fascículo (IssueProc) divergente do PID do core (legacy_issue):

    - missing_collections: coleções do periódico sem PID no core
    - conflicts: IssueProc com PID diferente do PID do core
    - multiple: mais de um IssueProc para o fascículo na coleção

    O PID do fascículo é corrigido no core (legacy_issue); o IssueProc não
    é alterado pelo Upload.
    """

    def __init__(self, issue, missing_collections, conflicts, multiple=None):
        self.issue = issue
        self.missing_collections = missing_collections
        self.conflicts = conflicts
        self.multiple = multiple or []
        super().__init__(
            f"Issue PID mismatch for {issue}: missing collections {missing_collections}, "
            f"conflicts {conflicts}, multiple {self.multiple}"
        )


class IncompleteIdFileReadingError(ProcBaseException):
    """Leitura de title.id ou issue.id interrompida antes do fim."""
