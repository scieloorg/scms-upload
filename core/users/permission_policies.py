from django.contrib.admin.utils import unquote
from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import get_object_or_404
from django.utils.functional import cached_property
from wagtail.permission_policies import ModelPermissionPolicy
from wagtail.snippets.views.snippets import (
    CopyView,
    DeleteView,
    EditView,
    HistoryView,
    IndexView,
    InspectView,
    RevisionsCompareView,
    RevisionsUnscheduleView,
    UnpublishView,
    UsageView,
)

from core.users.scoped_queryset import get_scoped_choices_queryset, scope_by_membership
from team.permissions import get_model_permission_code

SNIPPET_ACTIONS = {"edit": "change", "delete": "delete", "copy": "add"}


class SuperuserOnlyModelPermissionPolicy(ModelPermissionPolicy):
    def user_has_permission(self, user, action):
        return bool(
            user and user.is_superuser and super().user_has_permission(user, action)
        )

    def user_has_any_permission(self, user, actions):
        return bool(
            user
            and user.is_superuser
            and super().user_has_any_permission(user, actions)
        )


class TeamScopedViewBase:
    viewset = None

    def get_queryset(self):
        if self.viewset:
            return self.viewset.get_queryset(self.request)
        return super().get_queryset()


class TeamScopedEditView(TeamScopedViewBase, EditView):
    def save_instance(self):
        instance = self.form.save(commit=False)
        if hasattr(instance, "updated_by"):
            instance.updated_by = self.request.user
        instance.save()
        if hasattr(self.form, "save_m2m"):
            self.form.save_m2m()
        return instance


class TeamScopedDeleteView(TeamScopedViewBase, DeleteView):
    pass


class TeamScopedInspectView(TeamScopedViewBase, InspectView):
    def get_object(self, queryset=None):
        if queryset is None:
            queryset = self.get_queryset()
        return get_object_or_404(queryset, pk=unquote(str(self.pk)))


class TeamScopedCopyView(TeamScopedViewBase, CopyView):
    def get_object(self, queryset=None):
        if queryset is None:
            queryset = self.get_queryset()
        return get_object_or_404(
            queryset, pk=unquote(str(self.kwargs[self.pk_url_kwarg]))
        )


class TeamScopedHistoryView(TeamScopedViewBase, HistoryView):
    pass


class TeamScopedRevisionsCompareView(TeamScopedViewBase, RevisionsCompareView):
    pass


class TeamScopedRevisionsUnscheduleView(TeamScopedViewBase, RevisionsUnscheduleView):
    pass


class TeamScopedUsageView(TeamScopedViewBase, UsageView):
    pass


class TeamScopedUnpublishView(TeamScopedViewBase, UnpublishView):
    pass


class ScopedFilterIndexView(IndexView):
    @cached_property
    def filters(self):
        filters = super().filters
        if filters is None:
            return None

        for field in filters.form.fields.values():
            if getattr(field, "queryset", None) is not None:
                field.queryset = get_scoped_choices_queryset(
                    self.request.user, field.queryset
                )
        return filters


class ScopedSnippetViewsMixin:
    index_view_class = ScopedFilterIndexView
    edit_view_class = TeamScopedEditView
    delete_view_class = TeamScopedDeleteView
    inspect_view_class = TeamScopedInspectView
    copy_view_class = TeamScopedCopyView
    history_view_class = TeamScopedHistoryView
    revisions_compare_view_class = TeamScopedRevisionsCompareView
    revisions_unschedule_view_class = TeamScopedRevisionsUnscheduleView
    usage_view_class = TeamScopedUsageView
    unpublish_view_class = TeamScopedUnpublishView

    def get_common_view_kwargs(self, **kwargs):
        view_kwargs = super().get_common_view_kwargs(**kwargs)
        view_kwargs["viewset"] = self
        return view_kwargs

    def get_permission_action(self, request):
        match = getattr(request, "resolver_match", None)
        return SNIPPET_ACTIONS.get(getattr(match, "url_name", None), "view")


class TeamScopedSnippetViewSetMixin(ScopedSnippetViewsMixin):
    journal_field = None
    collection_field = None
    scope_policy = None
    allow_unscoped_queryset = False

    def _validate_scope_configuration(self):
        has_field_scope = bool(self.journal_field or self.collection_field)
        has_policy_scope = self.scope_policy is not None
        has_global_opt_in = bool(self.allow_unscoped_queryset)

        modes = [has_field_scope, has_policy_scope, has_global_opt_in]

        if sum(modes) != 1:
            raise ImproperlyConfigured(
                f"{self.__class__.__name__} must configure exactly one scoping strategy: "
                f"relational fields (collection_field, journal_field), "
                f"scope_policy, or allow_unscoped_queryset=True (configured: {sum(modes)})"
            )

    def get_queryset(self, request):
        self._validate_scope_configuration()

        qs = super().get_queryset(request)
        if qs is None:
            qs = self.model._default_manager.all()

        if request.user and request.user.is_superuser:
            return qs

        action = self.get_permission_action(request)
        if not self.permission_policy.user_has_permission(request.user, action):
            return qs.none()

        if self.scope_policy:
            return self.scope_policy(request.user, qs, action).distinct()

        if self.allow_unscoped_queryset:
            return qs

        return scope_by_membership(
            request.user,
            qs,
            permission=get_model_permission_code(self.model, action),
            journal_field=self.journal_field,
            collection_field=self.collection_field,
        ).distinct()


class SuperuserOnlySnippetViewSetMixin(TeamScopedSnippetViewSetMixin):
    allow_unscoped_queryset = True

    @property
    def permission_policy(self):
        return SuperuserOnlyModelPermissionPolicy(self.model)

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user and request.user.is_superuser:
            return queryset
        return queryset.none()
