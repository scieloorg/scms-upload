"""
Testes das verificações do fluxo do Upload (upload.flow_checks), um arquivo
por módulo: cada função substitui uma condição do fluxo por um nome que
expressa o que é verificado.
"""

from types import SimpleNamespace
from unittest.mock import Mock

from upload import choices


def package_double(**kwargs):
    """Pacote com os atributos lidos pelas verificações do fluxo"""
    data = dict(
        numbers={"total_validations": 3},
        blocking_errors=0,
        critical_errors=0,
        status=choices.PACKAGE_STATUS_READY_TO_PREVIEW,
        is_validation_finished=True,
        qa_decision=None,
        change_role=None,
        requires_group_approval=False,
        linked=Mock(exists=Mock(return_value=False)),
        article=None,
        journal=None,
        issue=None,
    )
    data.update(kwargs)
    return SimpleNamespace(**data)
