import json
import logging
import traceback
import uuid

from django.db import models
from django.utils.translation import gettext_lazy as _
from wagtail.admin.panels import FieldPanel

from core.widgets import ReadOnlyPrettyJSONWidget
from core.utils.sanitize import sanitize_for_json
from tracker import choices


class ProcEventCreateError(Exception): ...


class UnexpectedEventCreateError(Exception): ...


class EventCreateError(Exception): ...


class EventReportSaveFileError(Exception): ...


class EventReportCreateError(Exception): ...


class EventReportDeleteEventsError(Exception): ...


def format_traceback(exc_traceback):
    return traceback.format_tb(exc_traceback)


class EventSaveError(Exception): ...


class BaseEvent(models.Model):
    name = models.CharField(_("name"), max_length=200)
    detail = models.JSONField(null=True, blank=True)
    created = models.DateTimeField(verbose_name=_("Creation date"), auto_now_add=True)
    completed = models.BooleanField(default=False, null=True, blank=True)

    class Meta:
        abstract = True

    @property
    def data(self):
        return {
            "name": self.name,
            "detail": self.detail,
            "created": self.created.isoformat(),
        }

    @classmethod
    def create(
        cls,
        name=None,
        detail=None,
    ):
        obj = cls()
        obj.detail = detail
        obj.name = name
        obj.completed = None
        obj.save()
        return obj

    def finish(self, completed, detail=None, errors=None, exceptions=None):
        try:
            self.completed = completed
            detail = detail or {}
            if errors:
                detail["errors"] = errors
            if exceptions:
                detail["exceptions"] = exceptions
                self.completed = False
            self.detail = detail
            self.save()
        except Exception as e:
            logging.exception(f"Error finishing Event: {e}")
            raise EventSaveError(f"Unable to create event: {e}")



class UnexpectedEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created = models.DateTimeField(verbose_name=_("Creation date"), auto_now_add=True)
    exception_type = models.TextField(_("Exception Type"), null=True, blank=True)
    exception_msg = models.TextField(_("Exception Msg"), null=True, blank=True)
    traceback = models.JSONField(null=True, blank=True)
    detail = models.JSONField(null=True, blank=True)
    item = models.CharField(
        _("Item"),
        max_length=256,
        null=True,
        blank=True,
    )
    action = models.CharField(
        _("Action"),
        max_length=256,
        null=True,
        blank=True,
    )

    panels = [
        FieldPanel("item", read_only=True),
        FieldPanel("action", read_only=True),
        FieldPanel("exception_type", read_only=True),
        FieldPanel("exception_msg", read_only=True),
        FieldPanel("traceback", widget=ReadOnlyPrettyJSONWidget()),
        FieldPanel("detail", widget=ReadOnlyPrettyJSONWidget()),
    ]
    class Meta:
        indexes = [
            models.Index(fields=["exception_type"]),
            models.Index(fields=["item"]),
            models.Index(fields=["action"]),
        ]
        ordering = ["-created"]

    def __str__(self):
        if self.item or self.action:
            return f"{self.action} {self.item} {self.exception_msg}"
        return f"{self.exception_msg}"

    @property
    def data(self):
        return dict(
            created=self.created.isoformat(),
            item=self.item,
            action=self.action,
            exception_type=self.exception_type,
            exception_msg=self.exception_msg,
            traceback=json.dumps(self.traceback),
            detail=json.dumps(self.detail),
        )

    @classmethod
    def create(
        cls,
        e=None,
        exception=None,
        exc_traceback=None,
        item=None,
        action=None,
        detail=None,
    ):
        try:
            exception = exception or e
            if exception:
                logging.exception(exception)

            obj = cls()
            obj.item = item
            obj.action = action
            obj.exception_msg = str(exception)
            obj.exception_type = str(type(exception))
            try:
                json.dumps(detail)
                obj.detail = detail
            except Exception as e:
                obj.detail = sanitize_for_json(detail)

            if exc_traceback:
                obj.traceback = traceback.format_tb(exc_traceback)
            obj.save()
            return obj
        except Exception as exc:
            raise UnexpectedEventCreateError(
                f"Unable to create unexpected event ({exception} {exc_traceback}). EXCEPTION {exc}"
            )


class TaskTracker(BaseEvent):
    item = models.CharField(_("Item"), max_length=200, null=True, blank=True)
    total_to_process = models.IntegerField(
        _("Total to process"), null=True, blank=True, default=0
    )
    total_processed = models.IntegerField(
        _("Total processed"), null=True, blank=True, default=0
    )
    updated = models.DateTimeField(verbose_name=_("Last update date"), auto_now=True)
    status = models.CharField(
        _("status"),
        choices=choices.TASK_TRACK_STATUS,
        max_length=11,
        null=True,
        blank=True,
        default=choices.TASK_TRACK_STATUS_STARTED,
    )
    # retomada (ver tracker.execution.resumable): a continuação aponta para
    # a execução que parou; progress guarda o checkpoint gravado durante a
    # execução
    task_id = models.CharField(_("Task id"), max_length=255, null=True, blank=True)
    parent = models.ForeignKey(
        "self",
        verbose_name=_("Continuation of"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="continuations",
    )
    continuation_number = models.PositiveIntegerField(
        _("Continuation number"), default=0
    )
    progress = models.JSONField(_("Progress"), null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["name"]),
            models.Index(fields=["status"]),
        ]
        ordering = ["-updated"]

    panels = [
        FieldPanel("item", read_only=True),
        FieldPanel("name", read_only=True),
        FieldPanel("completed", read_only=True),
        FieldPanel("total_to_process", read_only=True),
        FieldPanel("total_processed", read_only=True),
        FieldPanel("status", read_only=True),
        FieldPanel("continuation_number", read_only=True),
        FieldPanel("parent", read_only=True),
        FieldPanel("progress", widget=ReadOnlyPrettyJSONWidget()),
        FieldPanel("detail", widget=ReadOnlyPrettyJSONWidget()),
    ]

    @classmethod
    def create(
        cls,
        name=None,
        detail=None,
        item=None,
        parent=None,
        task_id=None,
    ):
        obj = cls()
        obj.detail = detail
        obj.name = name
        obj.completed = None
        obj.item = item
        obj.task_id = task_id
        obj.parent = parent
        obj.continuation_number = parent.continuation_number + 1 if parent else 0
        obj.save()
        return obj

    def update_progress(self, progress):
        """Grava o progresso (checkpoint) sem terminar a execução."""
        try:
            json.dumps(progress)
        except Exception:
            progress = sanitize_for_json(progress)
        self.progress = progress
        self.save(update_fields=["progress", "updated"])

    def finish(
        self,
        completed=True,
        exception=None,
        message_type=None,
        message=None,
        exc_traceback=None,
        detail=None,
        continued=False,
        progress=None,
    ):
        detail = detail or {}
        if exception:
            logging.exception(exception)
            detail["exception_message"] = str(exception)
            detail["exception_type"] = str(type(exception))
            completed = False
        if exc_traceback:
            detail["traceback"] = "".join(format_traceback(exc_traceback)).splitlines()
            completed = False
        if message_type:
            detail["message_type"] = message_type
        if message:
            detail["message"] = message
        try:
            json.dumps(detail)
        except Exception as exc_detail:
            detail = sanitize_for_json(detail)

        if detail:
            self.detail = detail
        if continued and completed:
            # parou de forma controlada; o resultado fica na continuação
            status = choices.TASK_TRACK_STATUS_CONTINUED
            completed = False
        elif completed:
            status = choices.TASK_TRACK_STATUS_FINISHED
        else:
            status = choices.TASK_TRACK_STATUS_INTERRUPTED
        if progress is not None:
            try:
                json.dumps(progress)
            except Exception:
                progress = sanitize_for_json(progress)
            self.progress = progress
        self.completed = completed
        self.status = status
        self.save()
