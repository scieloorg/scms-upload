from team.authorization import get_user_permission_journal_ids
from upload.permissions import FINISH_DEPOSIT, PUBLISH_PACKAGE, REQUEST_CORRECTION


def user_can_act_on_package(user, permission, package):
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True

    journal = package.effective_journal
    journal_id = journal.pk if journal else None

    return journal_id in get_user_permission_journal_ids(user, "upload", permission)


def user_can_decide_package(user, package):
    return any(
        user_can_act_on_package(user, permission, package)
        for permission in (REQUEST_CORRECTION, PUBLISH_PACKAGE)
    )


def user_can_submit_responses(user, package):
    return user_can_act_on_package(user, FINISH_DEPOSIT, package) and (
        user.is_superuser or package.creator_id == user.pk
    )
