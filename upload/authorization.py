from team.policies.journal import get_journal_ids_for_permission
from upload.permissions import (
    FINISH_DEPOSIT,
    PUBLISH_PACKAGE,
    REPUBLISH_PACKAGE,
    REQUEST_CORRECTION,
    SUBMISSION_PERMISSION,
)
from upload.querysets import get_scoped_package_queryset


def user_can_submit_for_journals(user, journal_ids):
    """
    Indica se o usuário pode depositar para todos os periódicos informados.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True

    allowed_ids = get_journal_ids_for_permission(user, SUBMISSION_PERMISSION)

    return allowed_ids.issuperset(journal_ids)


def user_can_act_on_package(user, permission, package):
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True

    journal = package.effective_journal
    journal_id = journal.pk if journal else None

    return journal_id in get_journal_ids_for_permission(user, f"upload.{permission}")


def user_can_decide_package(user, package):
    return any(
        user_can_act_on_package(user, permission, package)
        for permission in (REQUEST_CORRECTION, PUBLISH_PACKAGE)
    )


def user_can_republish_packages(user, package_ids):
    """
    Indica se todos os pacotes da seleção podem ser republicados pelo usuário.
    """
    requested_ids = set(package_ids)
    if not requested_ids:
        return False

    authorized_ids = (
        get_scoped_package_queryset(user, REPUBLISH_PACKAGE)
        .filter(pk__in=requested_ids)
        .values_list("pk", flat=True)
    )

    return requested_ids == set(authorized_ids)


def user_can_edit_responses(user, package):
    if not user_can_act_on_package(user, "change_xmlerrorreport", package):
        return False
    return user.is_superuser or user.pk in (package.creator_id, package.assignee_id)


def user_can_submit_responses(user, package):
    return user_can_act_on_package(user, FINISH_DEPOSIT, package) and (
        user.is_superuser or package.creator_id == user.pk
    )
