from wagtail.permission_policies import ModelPermissionPolicy

from team.permissions import get_model_permission_code
from team.policies.journal import (
    get_journal_ids_for_permission,
    has_active_collection_or_journal_scope,
)
from upload.permissions import SUBMISSION_PERMISSION


class UploadModelPermissionPolicy(ModelPermissionPolicy):
    def __init__(self, model, denied_actions=()):
        super().__init__(model)
        self.denied_actions = frozenset(denied_actions)

    def user_has_permission(self, user, action):
        if action in self.denied_actions or not user or not user.is_active:
            return False

        permission = get_model_permission_code(self.model, action)
        if permission == SUBMISSION_PERMISSION and not user.is_superuser:
            return bool(get_journal_ids_for_permission(user, permission))
        if not has_active_collection_or_journal_scope(user):
            return False

        return super().user_has_permission(user, action)

    def users_with_any_permission(self, actions):
        allowed_actions = set(actions) - self.denied_actions

        return super().users_with_any_permission(allowed_actions)
