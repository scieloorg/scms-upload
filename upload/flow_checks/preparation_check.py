"""
Verificações da preparação do pacote para a publicação: registro no
core, SPSPkg, Article e pid v2 do documento.
"""


def requires_qa_publication(qa, xml_changed):
    return bool(qa or xml_changed)


def requires_core_registration(xml_with_pre, sps_pkg):
    """
    O pid v3 do XML foi criado pelo pid provider local (falha de conexão com
    o central): o registro no core é necessário antes do site público
    """
    return bool(xml_with_pre.v3 and sps_pkg and not sps_pkg.registered_in_core)


def is_registered_in_core(sps_pkg):
    return bool(sps_pkg and sps_pkg.registered_in_core)


def requires_sps_pkg_update(
    xml_file_changed, force_update, is_linked_to_collection, sps_pkg
):
    """
    O SPSPkg da coleção tem que ser criado / atualizado: XML alterado,
    atualização forçada, pacote ainda não vinculado à coleção, não
    registrado no core ou com componentes não publicados no MinIO
    """
    return bool(
        xml_file_changed
        or force_update
        or not is_linked_to_collection
        or not sps_pkg.registered_in_core
        or not sps_pkg.valid_components
    )


def requires_article_update(article, sps_pkg):
    """Não há Article ou ele não é do SPSPkg da coleção"""
    return not article or article.sps_pkg_id != sps_pkg.id


def is_pid_v2_of_issue(pid_v2, issue_pid):
    """pid v2 do documento ("S" + PID do fascículo + sufixo) é do fascículo"""
    return bool(pid_v2 and issue_pid) and pid_v2[1:18] == issue_pid
