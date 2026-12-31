from django.db import migrations


def remove_default_groups(apps, schema_editor):
    database = schema_editor.connection.alias
    groups = apps.get_model("auth", "Group").objects.using(database)
    tasks = apps.get_model("wagtailcore", "GroupApprovalTask").objects.using(database)
    workflows = apps.get_model("wagtailcore", "Workflow").objects.using(database)

    default_groups = groups.filter(name__in=("Editors", "Moderators"))
    # Desativa as tarefas que ficariam sem grupo responsável pela aprovação.
    orphaned_tasks = tasks.filter(groups__in=default_groups).exclude(
        groups__in=groups.exclude(pk__in=default_groups)
    )
    affected_workflows = list(
        workflows.filter(workflow_tasks__task__in=orphaned_tasks).values_list(
            "pk", flat=True
        )
    )
    orphaned_tasks.update(active=False)
    workflows.filter(pk__in=affected_workflows).exclude(
        workflow_tasks__task__active=True
    ).update(active=False)
    default_groups.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("team", "0009_simplify_memberships"),
        ("wagtailcore", "0098_apitoken"),
    ]
    operations = [migrations.RunPython(remove_default_groups)]
