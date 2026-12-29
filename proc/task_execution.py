"""
Registro da execução das tarefas de ``proc.tasks``.

``ProcTaskExecution`` é o ``TaskExecution`` genérico (ver
``tracker.execution``) mais a distribuição de status de journal, issue e
article (``JournalProc``, ``IssueProc``, ``ArticleProc``) antes, durante e
depois da execução.
"""

from proc.controller import get_total_status_data
from tracker.execution import TaskExecution


class ProcTaskExecution(TaskExecution):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.journal_proc_id = None

    def update_total_status(self, label, issue_proc_id=None):
        """
        Registra a etapa ``label`` com a distribuição de status de
        journal/issue/article do periódico (``journal_proc_id``) e, se
        informado, do fascículo (ver ``TaskExecution.add_status``).
        """
        self.add_status(
            label, get_total_status_data(self.journal_proc_id, issue_proc_id)
        )
