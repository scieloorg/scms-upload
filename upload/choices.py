from django.utils.translation import gettext_lazy as _

WEBSITE_ENVIRONMENTS = (("QA", _("QA")), ("PUBLIC", _("Production")))
WEBSITE_ENVIRONMENT_LABELS = dict(WEBSITE_ENVIRONMENTS)

PUBLICATION_STATE_LABELS = {
    "queued": _("Awaiting publication"),
    "running": _("Publication in progress"),
    "failed": _("Last publication attempt failed"),
    "published": _("Published"),
    "unreleased": _("Not published"),
    "unconfirmed": _("Publication not confirmed"),
    "unavailable": _("Published"),
    "blocked": _("Publication not started"),
    "unverified": _("Published"),
}

PUBLICATION_STAGE_LABELS = {
    "journal": _("Journal publication"),
    "issue": _("Issue publication"),
    "article": _("Article publication"),
    "connection": _("Connection"),
    "authentication": _("Authentication"),
    "files": _("Publication files"),
}
PUBLICATION_FAILURE_REASONS = {
    "authentication": _("The destination refused authentication or permission."),
    "timeout": _(
        "The destination did not respond in time; publication could not be confirmed."
    ),
    "connection": _("A connection to the destination could not be established."),
    "data": _("The destination rejected the publication data."),
    "conflict": _("The publication conflicts with data already at the destination."),
    "service": _("The destination service reported an internal failure."),
    "files": _("A required publication file was not found."),
    "qa_required": _(
        "Production publication was not started because QA publication was not confirmed."
    ),
}
PUBLICATION_FAILURE_GUIDANCE = {
    "authentication": _(
        "Ask an administrator to check the destination credentials and permissions before retrying."
    ),
    "timeout": _(
        "Check whether the document is available at the destination before retrying. "
        "The request may have been received."
    ),
    "qa_required": _("Review the QA result before trying to publish in Production."),
}

PACKAGE_STATUS_SUBMITTED = "submitted"
PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION = "enqueued-for-validation"
PACKAGE_STATUS_VALIDATED_WITH_ERRORS = "validated-with-errors"
PACKAGE_STATUS_PENDING_CORRECTION = "pending-correction"
PACKAGE_STATUS_UNEXPECTED = "unexpected"
PACKAGE_STATUS_READY_TO_PREVIEW = "ready-to-preview"
PACKAGE_STATUS_PREVIEW = "preview"
PACKAGE_STATUS_READY_TO_PUBLISH = "ready-to-publish"
PACKAGE_STATUS_PUBLISHED = "published"
PACKAGE_STATUS_DEPUBLISHED = "depublished"
PACKAGE_STATUS_ARCHIVED = "archived"

PACKAGE_IN_PROGRESS_STATUSES = (
    PACKAGE_STATUS_SUBMITTED,
    PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION,
    PACKAGE_STATUS_VALIDATED_WITH_ERRORS,
    PACKAGE_STATUS_READY_TO_PREVIEW,
    PACKAGE_STATUS_PREVIEW,
    PACKAGE_STATUS_READY_TO_PUBLISH,
)

PACKAGE_STATUS_CHOICES = (
    (PACKAGE_STATUS_SUBMITTED, _("Submitted")),
    (PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION, _("Processing")),
    (PACKAGE_STATUS_VALIDATED_WITH_ERRORS, _("Validation issues found")),
    (PACKAGE_STATUS_PENDING_CORRECTION, _("Awaiting corrections")),
    (PACKAGE_STATUS_UNEXPECTED, _("Unexpected submission")),
    (PACKAGE_STATUS_READY_TO_PREVIEW, _("Publication on QA website authorized")),
    (PACKAGE_STATUS_PREVIEW, _("Published in QA")),
    (PACKAGE_STATUS_READY_TO_PUBLISH, _("Publication in Production authorized")),
    (PACKAGE_STATUS_PUBLISHED, _("Published in Production")),
    (PACKAGE_STATUS_ARCHIVED, _("Archived")),
)

EDITORIAL_PENDING_STATUSES = (
    PACKAGE_STATUS_PENDING_CORRECTION,
    PACKAGE_STATUS_VALIDATED_WITH_ERRORS,
)
PUBLICATION_RETRY_STATUSES = (
    PACKAGE_STATUS_READY_TO_PREVIEW,
    PACKAGE_STATUS_READY_TO_PUBLISH,
    *EDITORIAL_PENDING_STATUSES,
)

REVIEW_STATUSES = (
    PACKAGE_STATUS_VALIDATED_WITH_ERRORS,
    PACKAGE_STATUS_PREVIEW,
)
PACKAGE_ARCHIVED_STATUSES = (PACKAGE_STATUS_ARCHIVED, PACKAGE_STATUS_DEPUBLISHED)
QUEUE_LABELS = (
    ("all", _("All")),
    ("mine", _("My pending tasks")),
    ("review", _("In review")),
    ("corrections", _("In correction")),
    ("archived", _("Archived")),
)

DOCUMENT_WORK_STATUS_SUBMITTED = "submitted"
DOCUMENT_WORK_STATUS_ENQUEUED_FOR_VALIDATION = "enqueued-for-validation"
DOCUMENT_WORK_STATUS_PENDING_CORRECTION = "pending-correction"
DOCUMENT_WORK_STATUS_UNEXPECTED = "unexpected"
DOCUMENT_WORK_STATUS_ARCHIVED = "archived"
DOCUMENT_WORK_STATUS_DEPUBLISHED = "depublished"
DOCUMENT_WORK_STATUS_WORKING = "working"
DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE = "awaiting-new-package"
DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS = "awaiting-analysis"
DOCUMENT_WORK_STATUS_AWAITING_PUBLICATION_DECISION = "awaiting-publication-decision"
DOCUMENT_WORK_STATUS_NO_PENDING_WORK = "no-pending-work"

DOCUMENT_WORK_STATUS_CHOICES = (
    (DOCUMENT_WORK_STATUS_SUBMITTED, _("Submitted")),
    (DOCUMENT_WORK_STATUS_ENQUEUED_FOR_VALIDATION, _("Processing")),
    (DOCUMENT_WORK_STATUS_WORKING, _("Working")),
    (DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE, _("Awaiting new package")),
    (DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS, _("Awaiting analysis")),
    (
        DOCUMENT_WORK_STATUS_AWAITING_PUBLICATION_DECISION,
        _("Awaiting publication decision"),
    ),
    (DOCUMENT_WORK_STATUS_PENDING_CORRECTION, _("Awaiting corrections")),
    (DOCUMENT_WORK_STATUS_UNEXPECTED, _("Unexpected submission")),
    (DOCUMENT_WORK_STATUS_NO_PENDING_WORK, _("No pending work")),
    (DOCUMENT_WORK_STATUS_ARCHIVED, _("Archived")),
    (DOCUMENT_WORK_STATUS_DEPUBLISHED, _("Depublished")),
)
DOCUMENT_WORK_STATUS_LABELS = dict(DOCUMENT_WORK_STATUS_CHOICES)
DOCUMENT_ARCHIVED_WORK_STATUSES = (
    DOCUMENT_WORK_STATUS_ARCHIVED,
    DOCUMENT_WORK_STATUS_DEPUBLISHED,
)

CRITICAL_ERROR_DECISION = (
    (PACKAGE_STATUS_PENDING_CORRECTION, _("Awaiting corrections")),
    (PACKAGE_STATUS_VALIDATED_WITH_ERRORS, _("Validation issues found")),
)

QA_DECISION = (
    (PACKAGE_STATUS_DEPUBLISHED, _("Depublish")),
    (PACKAGE_STATUS_PENDING_CORRECTION, _("Request correction")),
    (PACKAGE_STATUS_READY_TO_PREVIEW, _("Publish on QA website")),
    (PACKAGE_STATUS_READY_TO_PUBLISH, _("Publish in Production")),
)

CRITICAL_APPROVAL_REASONS = (
    ("false_positive", _("Confirmed false positive")),
    ("correction_pending", _("Urgent publication with correction pending")),
    ("under_investigation", _("Publication authorized while the discrepancy is investigated")),
)

# Model Package, Field category
PC_ERRATUM = "erratum"
PC_UPDATE = "update"
PC_ADDENDUM = "addendum"
PC_RETRACTION = "retraction"
PC_PARTIAL_RETRACTION = "partial-retraction"
PC_NEW_DOCUMENT = "new-document"
PC_SYSTEM_GENERATED = "generated-by-the-system"

PACKAGE_CATEGORY = (
    (PC_UPDATE, _("Update")),
    (PC_ERRATUM, _("Erratum")),
    (PC_ADDENDUM, _("Addendum")),
    (PC_RETRACTION, _("Retraction")),
    (PC_PARTIAL_RETRACTION, _("Partial retraction")),
    (PC_NEW_DOCUMENT, _("New document")),
)

CPR_ORIGINAL = "original"
CPR_NOTICE = "notice"
CHANGE_PACKAGE_ROLE = (
    (CPR_ORIGINAL, _("Updated original")),
    (CPR_NOTICE, _("Change notice")),
)

# Model ValidationResult, campo que agrupo tipos de erro de validação, VR = Validation Report
VR_XML_OR_DTD = "xml_or_dtd"
VR_ASSET_AND_RENDITION = "asset_and_rendition"
VR_INDIVIDUAL_CONTENT = "individual_content"
VR_GROUP_CONTENT = "group_content"
VR_STYLESHEET = "stylesheet"
VR_PACKAGE_FILE = "package_file"

VAL_CAT_PACKAGE_FILE = "package-file"
VAL_CAT_UNEXPECTED = "unexpected"
VAL_CAT_FORBIDDEN_UPDATE = "forbidden-update"
VAL_CAT_ARTICLE_JOURNAL_COMPATIBILITY = "journal-incompatibility"
VAL_CAT_ARTICLE_IS_NOT_NEW = "article-is-not-new"
VAL_CAT_XML_FORMAT = "xml-format"
VAL_CAT_STYLE = "xml-style"
VAL_CAT_XML_CONTENT = "xml-content"
VAL_CAT_BIBLIOMETRICS_DATA = "bibliometrics-data"
VAL_CAT_SERVICES_DATA = "services-data"
VAL_CAT_DATA_CONSISTENCY = "data-consistency"
VAL_CAT_CRITERIA_ISSUES = "criteria-issues"
VAL_CAT_ASSET = "asset"
VAL_CAT_RENDITION = "rendition"
VAL_CAT_GROUP_DATA = "group"
VAL_CAT_QA_CONCLUSION = "qa-conclusion"


VALIDATION_CATEGORY = (
    (VAL_CAT_ARTICLE_JOURNAL_COMPATIBILITY, _("Journal compatibility")),
    (VAL_CAT_ARTICLE_IS_NOT_NEW, _("Existing article")),
    (VAL_CAT_XML_FORMAT, _("XML format")),
    (VAL_CAT_STYLE, _("XML style")),
    (VAL_CAT_XML_CONTENT, _("XML content")),
    (VAL_CAT_GROUP_DATA, _("Group data")),
    (VAL_CAT_BIBLIOMETRICS_DATA, _("Bibliometric data")),
    (VAL_CAT_SERVICES_DATA, _("Service data")),
    (VAL_CAT_DATA_CONSISTENCY, _("Data consistency")),
    (VAL_CAT_CRITERIA_ISSUES, _("Publication criteria")),
    (VAL_CAT_ASSET, _("Images and other files")),
    (VAL_CAT_RENDITION, _("Full-text files")),
    (VAL_CAT_PACKAGE_FILE, _("Package file")),
    (VAL_CAT_QA_CONCLUSION, _("QA conclusion")),
)

# Model ValidationResult, Field status
CATALOG_EXPECTED_VALUE_SOURCE = "catalog"
JOURNAL_METADATA_REPORT_TITLE = "XML Error Report: journal-meta"

REPORT_CREATION_NONE = ""
REPORT_CREATION_WIP = "doing"
REPORT_CREATION_DONE = "done"

REPORT_CREATION = (
    (REPORT_CREATION_DONE, _("Completed")),
    (REPORT_CREATION_WIP, _("In progress")),
    (REPORT_CREATION_NONE, _("Not specified")),
)

# Model ValidationResult, Field status
VALIDATION_RESULT_SUCCESS = "OK"
VALIDATION_RESULT_FAILURE = "ERROR"
VALIDATION_RESULT_CRITICAL = "CRITICAL"
VALIDATION_RESULT_BLOCKING = "BLOCKING"
VALIDATION_RESULT_UNKNOWN = "UKN"
VALIDATION_RESULT_WARNING = "WARNING"
VALIDATION_RESULT_INFO = "INFO"

VALIDATION_RESULT = (
    (VALIDATION_RESULT_BLOCKING, _("Blocking")),
    (VALIDATION_RESULT_CRITICAL, _("Critical")),
    (VALIDATION_RESULT_FAILURE, _("Error")),
    (VALIDATION_RESULT_UNKNOWN, _("Unknown")),
    (VALIDATION_RESULT_WARNING, _("Warning")),
    (VALIDATION_RESULT_SUCCESS, _("OK")),
)

# Include informational results in presentation/filtering without changing model choices.
VALIDATION_RESULT_DISPLAY = (
    *VALIDATION_RESULT[:-1],
    (VALIDATION_RESULT_INFO, _("Information")),
    VALIDATION_RESULT[-1],
)

# Model ErrorResolution, Field action
ER_REACTION_FIX = "to-fix"
ER_REACTION_NOT_TO_FIX = "not-to-fix"
ER_REACTION_IMPOSSIBLE_TO_FIX = "unable-to-fix"

ERROR_REACTION = (
    (ER_REACTION_FIX, _("The error will be fixed")),
    (
        ER_REACTION_IMPOSSIBLE_TO_FIX,
        _("Impossible to fix it"),
    ),
    (ER_REACTION_NOT_TO_FIX, _("There's disagreement about the error")),
)


# Model ErrorResolution, Field opinion
ER_DECISION_NO_CORRECTION_NEEDED = "accepted"
ER_DECISION_ACCEPTED_WITH_ERRORS = "accepted-with-error"
ER_DECISION_CORRECTION_REQUIRED = "to-fix"

ERROR_DECISION = (
    (ER_DECISION_ACCEPTED_WITH_ERRORS, _("Accepted with errors")),
    (ER_DECISION_NO_CORRECTION_NEEDED, _("Accepted")),
    (ER_DECISION_CORRECTION_REQUIRED, _("Correction required")),
)


STRICT_AUTO_PUBLICATION = "strict"
FLEXIBLE_AUTO_PUBLICATION = "flexible"
MANUAL_PUBLICATION = "manual"

PUBLICATION_RULE = (
    (FLEXIBLE_AUTO_PUBLICATION, _("Flexible auto publication")),
    (STRICT_AUTO_PUBLICATION, _("Strict auto publication")),
    (MANUAL_PUBLICATION, _("Manual publication")),
)

# liberação para o site público do artigo em mais de uma coleção
RELEASE_BY_COLLECTION = "by-collection"
RELEASE_WHEN_ALL_COLLECTIONS_APPROVE = "all-collections"

MULTICOLLECTION_RELEASE = (
    (
        RELEASE_BY_COLLECTION,
        _("In each collection, according to the rules of the collection"),
    ),
    (
        RELEASE_WHEN_ALL_COLLECTIONS_APPROVE,
        _("Only when the rules of all the collections approve"),
    ),
)

# nunca publicado antes
UNRELEASED = "unreleased"
# publicado
PUBLISHED = "published"
# despubicado
DEPUBLISHED = "depublished"

WEBSITE_STATUS = (
    (UNRELEASED, _("unreleased")),
    (PUBLISHED, _("published")),
    (DEPUBLISHED, _("depublished")),
)
