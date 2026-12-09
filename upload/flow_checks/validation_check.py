"""
Verificações da validação do pacote e da decisão sobre a sua
publicação: resultados da validação, regras de cada coleção e
decisões de QA.
"""

from upload import choices

AUTOMATIC_PUBLICATION_RULES = (
    choices.FLEXIBLE_AUTO_PUBLICATION,
    choices.STRICT_AUTO_PUBLICATION,
)

# status após a validação, do mais favorável ao menos favorável à
# continuidade do fluxo
POS_VALIDATION_STATUS_ORDER = (
    choices.PS_READY_TO_PREVIEW,
    choices.PS_VALIDATED_WITH_ERRORS,
    choices.PS_PENDING_CORRECTION,
)


def has_validation_results(package):
    return bool((package.numbers or {}).get("total_validations"))


def has_blocking_errors(package):
    return bool(package.blocking_errors)


def pending_xml_review_findings(findings):
    return findings.exclude(report__xml_producer_ack=True)


def findings_marked_for_correction(findings):
    # "Will fix" is also the initial value before the response is saved.
    return findings.filter(reaction=choices.ER_REACTION_FIX, updated_by__isnull=False)


def is_editorial_pending(status):
    return status in choices.EDITORIAL_PENDING_STATUSES


def is_automatic_publication_rule(publication_rule):
    return publication_rule in AUTOMATIC_PUBLICATION_RULES


def is_strict_publication_rule(publication_rule):
    return publication_rule == choices.STRICT_AUTO_PUBLICATION


def requires_correction(status):
    """O status decidido pela regra da coleção exige a correção do pacote"""
    return status == choices.PS_PENDING_CORRECTION


def requires_correction_for_critical_errors(validator, package):
    """Há erros críticos e a regra da coleção exige a correção deles"""
    return bool(package.critical_errors) and (
        validator.decision_for_critical_errors == choices.PS_PENDING_CORRECTION
    )


def requires_approval_of_all_collections(release):
    """
    A liberação automática do artigo em mais de uma coleção exige que as
    regras de todas as coleções a permitam
    """
    return release == choices.RELEASE_WHEN_ALL_COLLECTIONS_APPROVE


def most_favorable_status(statuses):
    """
    Status do pacote em várias coleções: o mais favorável à continuidade do
    fluxo (a coleção que exige correção não impede as demais; a publicação
    automática é decidida por coleção)
    """
    statuses = [status for status in statuses if status]
    for status in POS_VALIDATION_STATUS_ORDER:
        if status in statuses:
            return status
    return statuses[0] if statuses else None


def is_ready_for_system_decision(package, task_upload_workflow_publish_article):
    """
    O sistema pode decidir a publicação: há tarefa de publicação, o pacote
    está pronto para pré-visualização ou com pendências editoriais, e a
    validação terminou sem erros bloqueantes
    """
    if not task_upload_workflow_publish_article:
        return False
    if package.status not in (
        choices.PS_READY_TO_PREVIEW,
        *choices.EDITORIAL_PENDING_STATUSES,
    ):
        return False
    return (
        package.is_validation_finished
        and has_validation_results(package)
        and not has_blocking_errors(package)
    )


def producer_agreed_to_fix_errors(metrics):
    """O produtor de XML aceitou corrigir pelo menos um erro"""
    return bool((metrics or {}).get("reaction_to_fix"))


def is_decision_to_keep_in_review(qa_decision):
    return qa_decision in (
        choices.PS_PENDING_QA_DECISION,
        choices.PS_PENDING_CORRECTION,
    )


def is_decision_to_publish(qa_decision):
    return qa_decision in (
        choices.PS_READY_TO_PREVIEW,
        choices.PS_READY_TO_PUBLISH,
    )


def is_decision_to_depublish(qa_decision):
    return qa_decision == choices.PS_DEPUBLISHED


def requires_joint_publication_decision(package):
    """Pacote de solicitação de mudança ou vinculado a outros pacotes"""
    return bool(package.requires_group_approval or package.linked.exists())
