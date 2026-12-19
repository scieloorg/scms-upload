from django.apps import apps
from django.contrib.auth import get_user_model
from django.db.models import Case, Exists, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce

from article import choices as article_choices
from team.authorization import get_user_permission_journal_ids
from team.models import (
    CollectionTeamMember,
    CompanyTeamMember,
    JournalTeamMember,
    active_contract_queryset,
    get_user_membership_ids,
)
from upload import choices, flow_checks
from upload.permissions import ACCESS_PACKAGES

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


def scope_package_queryset(qs, user, permission=None):
    if not user or not user.is_authenticated or not user.is_active:
        return qs.none()

    if user.is_superuser:
        return qs

    if permission:
        journal_ids = get_user_permission_journal_ids(user, "upload", permission)
        qs = qs.filter(package_journal_filter(journal_ids))

    own_unexpected_q = Q(
        creator=user,
        status=choices.PACKAGE_STATUS_UNEXPECTED,
    )

    membership = get_user_membership_ids(user)
    journal_list_ids = membership.get("journal_list_ids")

    if not journal_list_ids:
        return qs.filter(own_unexpected_q).distinct()

    scope_q = package_journal_filter(journal_list_ids)
    access_journal_ids = get_user_permission_journal_ids(
        user, "upload", ACCESS_PACKAGES
    )

    own_q = Q(creator=user) & (
        Q(journal__isnull=True) | scope_q | Q(status=choices.PACKAGE_STATUS_UNEXPECTED)
    )
    responsible_q = own_q | (Q(assignee=user) & scope_q)
    if membership["company_list_ids"]:
        colleague_contracts = active_contract_queryset().filter(
            company_id__in=membership["company_list_ids"],
            company__team_members__user_id=OuterRef("creator_id"),
            company__team_members__is_active_member=True,
            company__team_members__user__is_active=True,
            journal_id=Coalesce(
                OuterRef("journal_id"),
                OuterRef("issue__journal_id"),
                OuterRef("article__journal_id"),
            ),
        )
        responsible_q |= Q(Exists(colleague_contracts))

    if access_journal_ids:
        responsible_q |= package_journal_filter(access_journal_ids)

    return qs.filter(responsible_q).distinct()


def get_scoped_package_queryset(user, permission=None):
    Package = apps.get_model("upload", "Package")

    return scope_package_queryset(Package.objects.all(), user, permission=permission)


def xml_review_findings(package_id):
    XMLError = apps.get_model("upload", "XMLError")
    return XMLError.objects.filter(
        report__package_id=package_id, report__creation=choices.REPORT_CREATION_DONE
    )


def with_previous_publication(queryset):
    """Inclui a última versão anterior publicada dentro do escopo consultado."""
    public_article_page = (
        apps.get_model("article", "ArticleWebPage").objects.filter(
            article_id=OuterRef("article_id"), purpose=flow_checks.PUBLIC, fmt="html"
        )
        .exclude(Q(url__isnull=True) | Q(url=""))
        .order_by("pk")
    )
    previous_published_version = queryset.filter(
        document_root_id=OuterRef("document_root_id"),
        pk__lt=OuterRef("pk"),
        public_ws_status=choices.PUBLISHED,
    ).order_by("-created", "-pk")

    return queryset.annotate(
        previous_public_version_id=Subquery(previous_published_version.values("pk")[:1]),
        previous_publication_url=Subquery(
            previous_published_version.annotate(
                public_url=Subquery(public_article_page.values("url")[:1])
            )
            .values("public_url")[:1]
        ),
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
    pending_change = apps.get_model("article", "RequestArticleChange").objects.filter(
        article_id=OuterRef("article_id"), status=article_choices.RCS_PENDING
    ).order_by("-pk")

    return queryset.annotate(
        pending_change_type=Subquery(pending_change.values("change_type")[:1]),
        document_work_status=Case(
            *(
                When(status=package_status, then=Value(work_status))
                for package_status, work_status in DOCUMENT_WORK_STATUS_BY_PACKAGE_STATUS.items()
            ),
            When(
                pending_change_type__isnull=False,
                then=Value(choices.DOCUMENT_WORK_STATUS_AWAITING_NEW_PACKAGE),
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

    creator_scope = get_user_membership_ids(creator)
    company_ids = (
        active_contract_queryset()
        .filter(
            journal_id=journal_id,
            company_id__in=creator_scope["company_list_ids"],
        )
        .values_list("company_id", flat=True)
    )
    colleague_ids = CompanyTeamMember.objects.filter(
        company_id__in=company_ids,
        is_active_member=True,
    ).values_list("user_id", flat=True)
    candidates = Q(pk__in=colleague_ids)
    if journal_id in creator_scope["journal_list_ids"]:
        candidates |= Q(pk=creator.pk)

    return User.objects.filter(candidates, is_active=True).distinct()


def review_assignee_queryset(package):
    from_scope = correction_assignee_queryset(package)
    User = get_user_model()
    journal = package.effective_journal
    if not journal:
        return User.objects.none()

    collection_ids = journal.journal_collections.values_list("collection_id", flat=True)
    collection_users = CollectionTeamMember.objects.filter(
        collection_id__in=collection_ids,
        is_active_member=True,
    ).values_list("user_id", flat=True)
    journal_users = JournalTeamMember.objects.filter(
        journal=journal,
        is_active_member=True,
    ).values_list("user_id", flat=True)

    return User.objects.filter(
        Q(pk__in=collection_users) | Q(pk__in=journal_users) | Q(pk__in=from_scope),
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
