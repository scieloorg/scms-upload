from unittest.mock import patch

from celery import Celery
from django.conf import settings


def test_celery_dispatches_task_with_default_time_limits():
    with Celery(set_as_current=False) as app:
        app.config_from_object(settings, namespace="CELERY")

        @app.task(shared=False)
        def sample_task():
            pass

        with patch.object(app, "send_task") as send_task:
            sample_task.apply_async()

        send_task.assert_called_once()
        options = send_task.call_args.kwargs
        assert options["soft_time_limit"] == settings.CELERY_TASK_SOFT_TIME_LIMIT
        assert options["time_limit"] == settings.CELERY_TASK_TIME_LIMIT
        assert 0 < options["soft_time_limit"] <= options["time_limit"]
