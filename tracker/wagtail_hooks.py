from django.urls import include, path, reverse
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.admin.menu import Menu, MenuItem, SubmenuMenuItem
from wagtail.admin.ui.tables import UpdatedAtColumn
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from core.users.permission_policies import TeamScopedSnippetViewSetMixin
from tracker.models import TaskTracker, UnexpectedEvent


class UnexpectedEventViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
    model = UnexpectedEvent
    allow_unscoped_queryset = True
    menu_icon = "warning"
    menu_label = _("Unexpected Events")
    menu_order = 200
    add_to_settings_menu = False
    list_per_page = 10

    list_display = [
        "item",
        "action",
        "exception_type",
        "exception_msg",
        "created",
    ]

    list_filter = [
        "action",
        "exception_type",
        "created",
    ]

    search_fields = [
        "exception_msg",
        "detail",
        "action",
        "item",
    ]

    # Campos para a view de inspeção (read-only)
    inspect_view_enabled = True
    inspect_view_fields = [
        "action",
        "item",
        "exception_type",
        "exception_msg",
        "traceback",
        "detail",
        "created",
    ]


class TaskTrackerViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
    model = TaskTracker
    allow_unscoped_queryset = True
    menu_icon = "tasks"
    menu_label = _("Event Tracker")
    menu_order = 200
    add_to_settings_menu = False
    list_per_page = 10

    list_display = [
        "name",
        "item",
        "total_to_process",
        "total_processed",
        "status",
        "continuation_number",
        "created",
        UpdatedAtColumn(),  # Coluna especial para 'updated'
    ]

    list_filter = [
        "status",
        "name",
        "created",
        "updated",
    ]

    search_fields = ["name", "item"]

    # View de inspeção
    inspect_view_enabled = True
    inspect_view_fields = [
        "name",
        "item",
        "status",
        "created",
        "updated",
        "task_id",
        "continuation_number",
        "parent",
        "progress",
    ]


class TrackerViewSetGroup(SnippetViewSetGroup):
    items = [
        TaskTrackerViewSet,
        UnexpectedEventViewSet,
    ]
    menu_icon = "folder"
    menu_label = _("Event Monitoring")
    menu_name = "event-monitoring"
    menu_order = 1


register_snippet(TrackerViewSetGroup)


@hooks.register("register_admin_urls")
def register_task_launcher_urls():
    return [
        path(
            "tracker/tasks/",
            include("tracker.launcher.urls", namespace="task_launcher"),
        ),
    ]


@hooks.register("construct_main_menu")
def add_run_tasks_to_scheduled_tasks_menu(request, menu_items):
    """
    Acrescenta "Executar tarefas" (ver tracker.launcher) ao submenu
    "Tarefas agendadas", só para superusuários. O submenu é substituído
    por uma cópia para não alterar o menu compartilhado entre as
    requisições.
    """
    if not request.user.is_superuser:
        return
    for index, item in enumerate(menu_items):
        if item.name == "scheduled-tasks" and isinstance(item, SubmenuMenuItem):
            run_tasks = MenuItem(
                _("Run tasks"),
                reverse("task_launcher:index"),
                name="run-tasks",
                icon_name="tasks",
                order=0,
            )
            submenu_items = [run_tasks] + list(
                item.menu.menu_items_for_request(request)
            )
            menu_items[index] = SubmenuMenuItem(
                item.label,
                Menu(items=submenu_items),
                name=item.name,
                icon_name=item.icon_name,
                classname=item.classname,
                order=item.order,
                attrs=item.attrs,
            )
            return
