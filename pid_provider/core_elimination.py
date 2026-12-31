"""
Envio ao Core do comando que elimina um PID v3 já eliminado no Upload.

É preciso eliminar nos dois: o Core atribui o PID v3 e o devolveria no próximo
registro do documento. A eliminação no Upload não depende da resposta do Core:
o que ele não confirma continua em ``PidV3Elimination`` para ser enviado de novo.
"""

from pid_provider.client import PidProviderAPIClient
from pid_provider.exceptions import APIPidProviderEliminatePidV3Error
from pid_provider.models import PidProviderConfig, PidV3Elimination

# respostas que seriam as mesmas para os demais comandos: sem autenticação, sem
# permissão ou versão do Core que ainda não recebe o comando
UNAVAILABLE_STATUS_CODES = (401, 403, 404)


class CoreEliminationError(Exception):
    """O Core não confirmou a eliminação do PID v3."""


class CoreElimination:
    """Comandos de uma execução: reusa o token."""

    def __init__(self):
        self.client = PidProviderAPIClient()
        # exists: sem configuração, client.enabled tentaria criar uma, vazia
        self.enabled = PidProviderConfig.objects.exists() and self.client.enabled
        # True se não adianta enviar os demais comandos
        self.unavailable = False

    def send(self, elimination_id):
        """
        Envia o comando e guarda a resposta. Levanta ``CoreEliminationError``
        se o Core não confirmar.
        """
        elimination = PidV3Elimination.objects.get(pk=elimination_id)
        if elimination.confirmed:
            return elimination
        try:
            response = self.client.eliminate_pid_v3(elimination.pid_v3)
        except APIPidProviderEliminatePidV3Error as e:
            response = {"error_type": type(e).__name__, "error_message": str(e)}
            self.unavailable = True
        elimination.set_core_response(response)
        if elimination.confirmed:
            return elimination
        if response.get("status_code") in UNAVAILABLE_STATUS_CODES:
            self.unavailable = True
        raise CoreEliminationError(
            "The PID v3 was eliminated from Upload, but not from Core yet. "
            f"The command will be sent again. Core response: {response}"
        )
