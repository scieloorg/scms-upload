from django import forms
from django.core.exceptions import PermissionDenied
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from wagtail.snippets.bulk_actions.snippet_bulk_action import SnippetBulkAction

from pid_provider.elimination_limits import (
    MAX_ISSUES,
    MAX_RECORDS,
    exceeds_limits,
)
from pid_provider.models import PidProviderXML
from pid_provider.record_elimination import get_articles
from pid_provider.tasks import task_eliminate_pid_provider_xml


class EliminationForm(forms.Form):
    confirmed = forms.BooleanField(
        label=_(
            "I have checked the records above and I want to eliminate them "
            "permanently"
        ),
        error_messages={
            "required": _("Please check this box to confirm the elimination.")
        },
    )


class EliminateBulkAction(SnippetBulkAction):
    """
    Agenda a eliminação dos registros selecionados na listagem.

    Substitui a exclusão em lote padrão do Wagtail (mesmo ``action_type``),
    que apagaria só o registro e deixaria o artigo publicado.
    """

    display_name = _("Eliminate")
    aria_label = _("Eliminate selected PID records and unpublish their articles")
    action_type = "delete"
    action_priority = 30
    classes = {"serious"}
    template_name = "pid_provider/bulk_actions/confirm_elimination.html"
    form_class = EliminationForm
    models = [PidProviderXML]

    def dispatch(self, request, *args, **kwargs):
        if not (request.user.is_active and request.user.is_superuser):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    @property
    def selected_all(self):
        """
        "Selecionar todos os registros da listagem", que no Wagtail ignora a
        busca e os filtros: eliminaria todos os registros do sistema.
        """
        return "all" in self.request.GET.getlist("id")

    @classmethod
    def get_queryset(cls, model, object_ids):
        return model.objects.filter(pk__in=object_ids).prefetch_related(
            "collections", "collection_pids_v2__collection"
        )

    @cached_property
    def too_many_selected(self):
        """A seleção passa dos limites do lote (elimination_limits)."""
        if self.selected_all:
            return False
        ids = self.request.GET.getlist("id")
        return exceeds_limits(PidProviderXML.objects.filter(pk__in=ids))

    def get_actionable_objects(self):
        if self.selected_all or self.too_many_selected:
            return [], {"items_with_no_access": []}
        return super().get_actionable_objects()

    def object_context(self, obj):
        return {
            **super().object_context(obj),
            "total_articles": get_articles(obj).count(),
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["selected_all"] = self.selected_all
        context["too_many_selected"] = self.too_many_selected
        context["max_issues"] = MAX_ISSUES
        context["max_records"] = MAX_RECORDS
        context["records"] = [item["item"] for item in context["items"]]
        context["total_articles"] = sum(
            item["total_articles"] for item in context["items"]
        )
        return context

    def get_execution_context(self):
        return {**super().get_execution_context(), "user": self.request.user}

    @classmethod
    def execute_action(cls, objects, user=None, **kwargs):
        if objects:
            task_eliminate_pid_provider_xml.delay(
                user_id=user.id,
                username=user.username,
                pid_provider_xml_ids=[obj.pk for obj in objects],
            )
        return len(objects), 0

    def get_success_message(self, num_parent_objects, num_child_objects):
        if not num_parent_objects:
            return None
        return ngettext(
            "The elimination of %(count)d PID record was scheduled. "
            "Follow its progress in the Event Tracker.",
            "The elimination of %(count)d PID records was scheduled. "
            "Follow its progress in the Event Tracker.",
            num_parent_objects,
        ) % {"count": num_parent_objects}
