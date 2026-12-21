"""
Verificações do fluxo do Upload, um módulo por etapa do fluxo:

- reception_check: recepção
- validation_check: validação e decisão
- preparation_check: preparação para a publicação
- publication_check: publicação

Cada função substitui uma condição do fluxo por um nome que expressa o que
é verificado. As funções não consultam modelos diretamente (só recebem os
objetos): podem ser usadas por upload.models sem importação circular.

Os nomes de todos os módulos estão disponíveis em upload.flow_checks.
"""

from upload.flow_checks.reception_check import (  # noqa: F401
    is_waiting_for_reception,
    has_submitted_file,
    is_authorized_to_submit_for_journal,
    is_authorized_for_registered_article,
    has_collections_to_receive,
    is_reception_blocked,
    is_reception_accepted,
    requires_registered_pid_in_xml,
    requires_article_status_update_on_reception,
)
from upload.flow_checks.validation_check import (  # noqa: F401
    AUTOMATIC_PUBLICATION_RULES,
    POS_VALIDATION_STATUS_ORDER,
    has_validation_results,
    has_blocking_errors,
    pending_xml_review_findings,
    reviewable_xml_findings,
    findings_marked_for_correction,
    is_editorial_pending,
    is_automatic_publication_rule,
    is_strict_publication_rule,
    is_xml_review_closed,
    requires_correction,
    requires_correction_for_critical_errors,
    is_production_approval_with_critical_errors,
    requires_decision_justification,
    requires_exceptional_publication_approval,
    requires_manual_publication_correction,
    requires_approval_of_all_collections,
    most_favorable_status,
    is_ready_for_system_decision,
    is_decision_to_publish,
    is_decision_to_depublish,
    requires_joint_publication_decision,
)
from upload.flow_checks.preparation_check import (  # noqa: F401
    requires_qa_publication,
    requires_core_registration,
    is_registered_in_core,
    requires_sps_pkg_update,
    requires_article_update,
    is_pid_v2_of_issue,
)
from upload.flow_checks.publication_check import (  # noqa: F401
    QA,
    PUBLIC,
    get_collection_websites,
    get_publication_operation_name,
    keeps_public_approval_after_qa,
    should_mark_as_preview_after_qa,
    updates_article_status_on_qa,
    is_publication_completed,
    get_publication_retry,
)
