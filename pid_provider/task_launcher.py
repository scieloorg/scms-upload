"""
Tasks de ``pid_provider.tasks`` que podem ser disparadas pela interface web do
admin (ver ``tracker.launcher``).
"""

from django.utils.translation import gettext_lazy as _

from tracker.launcher import LaunchableTask, register

SEND_ELIMINATIONS = LaunchableTask(
    key="send_pid_v3_eliminations_to_core",
    task_path="pid_provider.tasks.task_send_pid_v3_eliminations_to_core",
    group=_("PID records"),
    label=_("Send PID v3 eliminations to Core"),
    description=_(
        "Sends again to Core the PIDs v3 that were eliminated here and that "
        "Core has not eliminated yet."
    ),
    fields={},
    sections=(),
    tracker_names=("pid_provider.tasks.task_send_pid_v3_eliminations_to_core",),
)

register(SEND_ELIMINATIONS)
