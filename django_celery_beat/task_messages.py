"""Localized feedback for periodic task actions."""

from django.utils.translation import ngettext


def task_update_message(count, action):
    if action == "enabled":
        message = ngettext(
            "{count} task was successfully enabled",
            "{count} tasks were successfully enabled",
            count,
        )
    elif action == "disabled":
        message = ngettext(
            "{count} task was successfully disabled",
            "{count} tasks were successfully disabled",
            count,
        )
    elif action == "toggled":
        message = ngettext(
            "{count} task was successfully toggled",
            "{count} tasks were successfully toggled",
            count,
        )
    else:
        raise ValueError("Unknown task action: {}".format(action))

    return message.format(count=count)


def task_run_message(count):
    message = ngettext(
        "{count} task was successfully run",
        "{count} tasks were successfully run",
        count,
    )

    return message.format(count=count)
