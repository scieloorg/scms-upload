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

from upload.flow_checks.preparation_check import (  # noqa: F401
    is_pid_v2_of_issue,
    is_registered_in_core,
    requires_article_update,
    requires_core_registration,
    requires_qa_publication,
    requires_sps_pkg_update,
)
from upload.flow_checks.publication_check import (  # noqa: F401
    PUBLIC,
    QA,
    get_collection_websites,
    get_publication_operation_name,
    get_publication_retry,
    is_publication_completed,
    keeps_public_approval_after_qa,
    should_mark_as_preview_after_qa,
    updates_article_status_on_qa,
)
from upload.flow_checks.reception_check import (  # noqa: F401
    has_collections_to_receive,
    has_submitted_file,
    is_reception_accepted,
    is_reception_blocked,
    is_waiting_for_reception,
    requires_article_status_update_on_reception,
    requires_registered_pid_in_xml,
)
from upload.flow_checks.validation_check import (  # noqa: F401
    AUTOMATIC_PUBLICATION_RULES,
    POS_VALIDATION_STATUS_ORDER,
    findings_marked_for_correction,
    has_blocking_errors,
    has_validation_results,
    is_automatic_publication_rule,
    is_decision_to_depublish,
    is_decision_to_publish,
    is_editorial_pending,
    is_production_approval_with_critical_errors,
    is_ready_for_system_decision,
    is_strict_publication_rule,
    is_xml_review_closed,
    most_favorable_status,
    pending_xml_review_findings,
    requires_approval_of_all_collections,
    requires_correction,
    requires_correction_for_critical_errors,
    requires_decision_justification,
    requires_joint_publication_decision,
    requires_manual_publication_correction,
)
