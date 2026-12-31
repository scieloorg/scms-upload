"""
Verificações da recepção do pacote: depósito e coleções
em que o pacote é recebido.
"""

from upload import choices


def is_waiting_for_reception(package):
    """Pacote submetido, ainda não enfileirado para a validação"""
    return package.status == choices.PACKAGE_STATUS_SUBMITTED


def has_submitted_file(package):
    """O arquivo ZIP submetido ainda está disponível"""
    return bool(package.file) and package.file.storage.exists(package.file.name)


def has_collections_to_receive(collections):
    """O periódico do XML está ativo em pelo menos uma coleção na recepção"""
    return bool(collections)


def is_reception_blocked(response, package):
    """A recepção falhou ou não identificou o periódico / fascículo do pacote"""
    return bool(
        response.get("error_message") or not package.journal or not package.issue
    )


def is_reception_accepted(response):
    """A recepção terminou sem erro bloqueante: seguem as validações"""
    return response.get("error_level") != choices.VALIDATION_RESULT_BLOCKING


def requires_registered_pid_in_xml(registered_pid, xml_pid):
    """O XML não tem o PID já registrado para o documento"""
    return bool(registered_pid) and not xml_pid


def requires_article_status_update_on_reception(package):
    """Pacote de artigo já existente, fora de uma solicitação de mudança"""
    return bool(package.article) and not package.change_role
