import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.contrib.admin.sites import AdminSite
from django.test import override_settings
from django.utils.translation import gettext, override

from django_celery_beat.admin import PeriodicTaskAdmin
from django_celery_beat.models import PeriodicTask
from django_celery_beat.task_messages import task_run_message, task_update_message

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def compiled_locales(tmp_path_factory):
    directory = tmp_path_factory.mktemp("task-message-locales")
    locale_paths = []

    for domain in ("locale", "django_celery_beat/locale"):
        target_root = directory / domain
        locale_paths.append(str(target_root))

        for source in (ROOT / domain).glob("*/LC_MESSAGES/django.po"):
            relative = source.relative_to(ROOT / domain)
            target = (target_root / relative).with_suffix(".mo")
            target.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["msgfmt", "--check", "-o", str(target), str(ROOT / domain / relative)],
                check=True,
                capture_output=True,
            )

    with override_settings(LOCALE_PATHS=locale_paths):
        yield


@pytest.mark.parametrize("count", [0, 1, 2])
@pytest.mark.parametrize(
    "action, singular, plural",
    [
        ("enabled", "habilitada", "habilitadas"),
        ("disabled", "desabilitada", "desabilitadas"),
        ("toggled", "alternada", "alternadas"),
    ],
)
def test_task_updates_use_portuguese_verbs_and_plurals(
    compiled_locales, count, action, singular, plural
):
    with override("pt-br"):
        message = task_update_message(count, action)

    if count > 1:
        assert message == f"{count} tarefas foram {plural} com sucesso"
    else:
        assert message == f"{count} tarefa foi {singular} com sucesso"


@pytest.mark.parametrize(
    "language, count, expected",
    [
        ("en", 2, "2 tasks were successfully run"),
        ("de", 2, "2 Aufgaben wurden erfolgreich ausgeführt"),
        ("fr", 2, "2 tâches ont été exécutées avec succès"),
        ("ko", 5, "5개 태스크가 성공적으로 실행되었습니다"),
        ("ru", 5, "5 задач успешно выполнено"),
        ("zh-hans", 2, "已成功运行 2 个任务"),
        ("es", 1, "1 tarea se ejecutó correctamente"),
        ("es", 2, "2 tareas se ejecutaron correctamente"),
        ("pt-br", 1, "1 tarefa foi executada com sucesso"),
        ("pt-br", 2, "2 tarefas foram executadas com sucesso"),
        ("pt-pt", 2, "2 tarefas foram executadas com sucesso"),
        ("af-za", 2, "2 take is suksesvol uitgevoer"),
        ("ru-ru", 1, "1 задача успешно выполнена"),
        ("ru-ru", 2, "2 задачи успешно выполнены"),
        ("ru-ru", 5, "5 задач успешно выполнено"),
        ("ru-ru", 21, "21 задача успешно выполнена"),
        ("ru-ru", 22, "22 задачи успешно выполнены"),
        ("it", 1, "1 attività è stata eseguita correttamente"),
        ("it", 2, "2 attività sono state eseguite correttamente"),
    ],
)
def test_task_runs_follow_each_languages_plural_rules(
    compiled_locales, language, count, expected
):
    with override(language):
        assert task_run_message(count) == expected


@pytest.mark.parametrize(
    "language, expected",
    [
        ("en", 'task "example.task" not found'),
        ("es", 'tarea "example.task" no encontrada'),
        ("pt-br", 'tarefa "example.task" não encontrada'),
        ("pt-pt", 'tarefa "example.task" não encontrada'),
        ("af-za", 'taak "example.task" nie gevind nie'),
        ("ru-ru", "задача «example.task» не найдена"),
        ("it", 'attività "example.task" non trovata'),
    ],
)
def test_missing_task_is_translated_before_name_is_inserted(
    compiled_locales, language, expected
):
    model_admin = PeriodicTaskAdmin(PeriodicTask, AdminSite())
    model_admin.celery_app = Mock()
    model_admin.celery_app.tasks.get.return_value = None
    model_admin.message_user = Mock()
    task = SimpleNamespace(
        task="example.task", args="[]", kwargs="{}", queue=None, name="Example"
    )

    with override(language):
        model_admin.run_tasks(Mock(), [task])

    assert str(model_admin.message_user.call_args.args[1]) == expected


@pytest.mark.parametrize(
    "language, expected", [("es", "Ejecutar"), ("ru-ru", "Выполнить")]
)
def test_run_label_means_execute_a_task(compiled_locales, language, expected):
    with override(language):
        assert gettext("Run") == expected
