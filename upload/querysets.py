from django.apps import apps
from django.contrib.auth import get_user_model
from django.db.models import Case, Exists, OuterRef, Q, Value, When
from django.db.models.functions import Coalesce

from team.policies.journal import get_journal_ids_for_permission
from team.policies.scopes import get_user_scope_ids
from team.querysets import (
    get_active_collection_memberships_for_journal,
    get_active_memberships,
    get_company_ids_under_contracts,
    get_current_contracts_for_company_member,
)
from upload import choices, flow_checks
from upload.permissions import ACCESS_PACKAGES, ASSIGN_PACKAGE

DOCUMENT_WORK_STATUS_BY_PACKAGE_STATUS = {
    choices.PACKAGE_STATUS_SUBMITTED: choices.DOCUMENT_WORK_STATUS_SUBMITTED,
    choices.PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION: choices.DOCUMENT_WORK_STATUS_ENQUEUED_FOR_VALIDATION,
    choices.PACKAGE_STATUS_UNEXPECTED: choices.DOCUMENT_WORK_STATUS_UNEXPECTED,
    choices.PACKAGE_STATUS_ARCHIVED: choices.DOCUMENT_WORK_STATUS_ARCHIVED,
    choices.PACKAGE_STATUS_DEPUBLISHED: choices.DOCUMENT_WORK_STATUS_DEPUBLISHED,
}


def package_journal_filter(journal_ids):
    return (
        Q(journal__in=journal_ids)
        | Q(journal__isnull=True, issue__journal__in=journal_ids)
        | Q(
            journal__isnull=True,
            issue__journal__isnull=True,
            article__journal__in=journal_ids,
        )
    )


def visible_package_filter(user):
    journal_ids = get_journal_ids_for_permission(user, "upload.view_package")
    own_unexpected = Q(creator=user, status=choices.PACKAGE_STATUS_UNEXPECTED)
    if not journal_ids:
        return own_unexpected

    own_unidentified = Q(
        creator=user,
        journal__isnull=True,
        issue__journal__isnull=True,
        article__journal__isnull=True,
    )
    return package_journal_filter(journal_ids) | own_unexpected | own_unidentified


def scope_package_queryset(qs, user, permission=None):
    if not user or not user.is_authenticated or not user.is_active:
        return qs.none()
    if user.is_superuser:
        return qs

    qs = qs.filter(visible_package_filter(user))
    if permission:
        journal_ids = get_journal_ids_for_permission(user, f"upload.{permission}")
        qs = qs.filter(package_journal_filter(journal_ids))

    if permission == ASSIGN_PACKAGE:
        qs = qs.filter(
            Q(assignee=user)
            | submission_access_filter(user, f"upload.{ASSIGN_PACKAGE}")
        )
    return qs.distinct()


def packages_for_submissions(user):
    qs = get_scoped_package_queryset(user)
    if user.is_superuser:
        return qs
    return qs.filter(
        submission_access_filter(user, "upload.view_packagezip")
    ).distinct()


def contracts_shared_with_depositor(company_ids):
    """Match a company that employs the depositor and has a current contract with the journal."""
    journal_id = Coalesce(
        OuterRef("journal_id"),
        OuterRef("issue__journal_id"),
        OuterRef("article__journal_id"),
    )

    return get_current_contracts_for_company_member(
        company_ids, OuterRef("creator_id"), journal_id
    )


def submission_access_filter(user, permission):
    scope = get_user_scope_ids(
        user, permission, include_contracts=False, expand_collections=False
    )
    company_ids = scope["company_list_ids"]
    journal_ids = get_journal_ids_for_permission(user, f"upload.{ACCESS_PACKAGES}")

    access = Q(creator=user)
    if company_ids:
        access |= Q(Exists(contracts_shared_with_depositor(company_ids)))
    if journal_ids:
        access |= package_journal_filter(journal_ids)
    return access


def get_scoped_package_queryset(user, permission=None):
    Package = apps.get_model("upload", "Package")

    return scope_package_queryset(Package.objects.all(), user, permission=permission)


def get_archivable_packages(user):
    """
    Retorna os pacotes inesperados que o usuário pode arquivar.
    """
    package_model = apps.get_model("upload", "Package")
    packages = package_model.objects.filter(status=choices.PACKAGE_STATUS_UNEXPECTED)
    if not user or not user.has_perm("upload.change_package"):
        return packages.none()

    editable_ids = get_scoped_package_queryset(user, "change_package").values("pk")

    return packages.filter(Q(creator=user) | Q(pk__in=editable_ids))


def xml_review_findings(package_id):
    XMLError = apps.get_model("upload", "XMLError")
    return XMLError.objects.filter(
        report__package_id=package_id, report__creation=choices.REPORT_CREATION_DONE
    )


def current_critical_publication_approval(package_id):
    """A aprovação só vale enquanto for a última decisão concluída do pacote."""
    decisions = apps.get_model("upload", "UploadProcResult").objects.filter(
        name="process_qa_decision", completed=True
    )
    later_completed_decisions = decisions.filter(
        proc_id=OuterRef("proc_id"), pk__gt=OuterRef("pk")
    )
    return decisions.filter(
        proc_id=package_id, detail__critical_publication_approved=True
    ).exclude(Exists(later_completed_decisions))


def with_document_work_status(queryset):
    findings = xml_review_findings(OuterRef("pk"))
    pending = flow_checks.pending_xml_review_findings(findings)
    corrections = flow_checks.findings_marked_for_correction(findings)
    return queryset.annotate(
        document_work_status=Case(
            *(
                When(status=package_status, then=Value(work_status))
                for package_status, work_status in DOCUMENT_WORK_STATUS_BY_PACKAGE_STATUS.items()
            ),
            When(
                Q(
                    critical_errors__gt=0,
                    qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
                    blocking_errors=0,
                )
                & Exists(current_critical_publication_approval(OuterRef("pk"))),
                then=Value(choices.DOCUMENT_WORK_STATUS_NO_PENDING_WORK),
            ),
            When(
                Q(xml_review_closed_for_resubmission=True) | Q(critical_errors__gt=0),
                then=Value(choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE),
            ),
            When(
                Q(qa_decision=choices.PACKAGE_STATUS_PENDING_CORRECTION)
                | Q(blocking_errors__gt=0),
                then=Value(choices.DOCUMENT_WORK_STATUS_PENDING_CORRECTION),
            ),
            When(
                Q(Exists(pending)) | Q(Exists(corrections)),
                then=Value(choices.DOCUMENT_WORK_STATUS_WORKING),
            ),
            When(
                (
                    Q(status=choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS)
                    | Q(Exists(findings))
                )
                & ~Q(qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH),
                then=Value(choices.DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS),
            ),
            When(
                status=choices.PACKAGE_STATUS_PENDING_CORRECTION,
                then=Value(choices.DOCUMENT_WORK_STATUS_PENDING_CORRECTION),
            ),
            When(
                Q(status=choices.PACKAGE_STATUS_PREVIEW)
                & ~Q(public_ws_status=choices.PUBLISHED)
                & ~Q(qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH),
                then=Value(choices.DOCUMENT_WORK_STATUS_AWAITING_PUBLICATION_DECISION),
            ),
            default=Value(choices.DOCUMENT_WORK_STATUS_NO_PENDING_WORK),
        )
    )


def correction_assignee_queryset(package):
    User = get_user_model()
    creator = package.creator
    journal = package.effective_journal
    journal_id = journal.pk if journal else None
    if not creator or not journal_id:
        return User.objects.none()

    creator_scope = get_user_scope_ids(creator)
    company_ids = get_company_ids_under_contracts([journal_id]).filter(
        company_id__in=creator_scope["company_list_ids"]
    )
    colleague_ids = get_active_memberships(
        "team.CompanyMembership", company_id__in=company_ids
    ).values_list("user_id", flat=True)
    candidates = Q(pk__in=colleague_ids)
    if journal_id in creator_scope["journal_list_ids"]:
        candidates |= Q(pk=creator.pk)

    return User.objects.filter(candidates, is_active=True).distinct()


def review_assignee_queryset(package):
    User = get_user_model()
    journal = package.effective_journal
    if not journal:
        return User.objects.none()

    correction_candidates = correction_assignee_queryset(package)
    collection_users = get_active_collection_memberships_for_journal(
        journal
    ).values_list("user_id", flat=True)
    journal_users = get_active_memberships(
        "team.JournalMembership", journal=journal
    ).values_list("user_id", flat=True)

    return User.objects.filter(
        Q(pk__in=collection_users)
        | Q(pk__in=journal_users)
        | Q(pk__in=correction_candidates),
        is_active=True,
    ).distinct()


def documents_for_queue(queryset, user, params, *, queue=None):
    if queue is None:
        queue = params.get("queue", "all")

    requested_work_status = params.get("status")
    queryset = with_document_work_status(queryset)
    package_zip_id = params.get("pkg_zip_id", "")
    if package_zip_id.isdecimal():
        queryset = queryset.filter(pkg_zip_id=package_zip_id)
    elif (
        queue != "archived"
        and requested_work_status not in choices.DOCUMENT_ARCHIVED_WORK_STATUSES
    ):
        queryset = queryset.model.active_document_attempts(queryset)

    return queryset.filter(_document_queue_filter(queue, user, requested_work_status))


def _document_queue_filter(queue, user, requested_work_status):
    if queue == "archived" or (
        queue == "all"
        and requested_work_status in choices.DOCUMENT_ARCHIVED_WORK_STATUSES
    ):
        return Q(status__in=choices.PACKAGE_ARCHIVED_STATUSES)

    active = ~Q(status__in=choices.PACKAGE_ARCHIVED_STATUSES)

    if queue == "mine":
        return active & Q(
            assignee=user,
            document_work_status__in=(
                choices.DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS,
                choices.DOCUMENT_WORK_STATUS_AWAITING_PUBLICATION_DECISION,
                choices.DOCUMENT_WORK_STATUS_WORKING,
                choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE,
                choices.DOCUMENT_WORK_STATUS_PENDING_CORRECTION,
            ),
        )

    if queue == "review":
        return active & Q(
            document_work_status=choices.DOCUMENT_WORK_STATUS_AWAITING_ANALYSIS
        )

    if queue == "corrections":
        return active & Q(
            document_work_status__in=(
                choices.DOCUMENT_WORK_STATUS_PENDING_CORRECTION,
                choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE,
            )
        )

    return active
