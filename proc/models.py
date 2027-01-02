import hashlib
import json
import logging
import os
import re
import sys
import traceback
from datetime import datetime, timedelta
from tempfile import TemporaryDirectory

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.core.files import File
from django.core.files.base import ContentFile
from django.db import IntegrityError, models, transaction
from django.db.models import Count, Q, F
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext_lazy as _
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from packtools.sps.pid_provider.xml_sps_lib import XMLWithPre
from packtools.sps.utils.xml_fixer import fix_inline_graphic_in_caption
from wagtail.admin.panels import (
    FieldPanel,
    InlinePanel,
    ObjectList,
    TabbedInterface,
)
from wagtail.models import Orderable
from wagtailautocomplete.edit_handlers import AutocompletePanel
from scielo_classic_website.htmlbody.html_body import HTMLContent

from collection import choices as collection_choices
from collection.models import Collection, WebSiteConfiguration
from core.widgets import ReadOnlyPrettyJSONWidget
from core.models import CommonControlField
from core.utils.file_utils import delete_files
from core.utils.sanitize import sanitize_for_json
from htmlxml.models import HTMLXML
from issue.models import Issue
from journal.choices import JOURNAL_AVAILABILTY_STATUS
from journal.models import Journal, JournalHistory
from migration import choices as migration_choices
from migration.controller import (
    PkgZipBuilder,
    XMLVersionXmlWithPreError,
    create_or_update_article,
    get_classic_website,
)
from migration.models import (
    IdFileRecord,
    JournalAcronIdFile,
    MigratedArticle,
    MigratedFile,
    MigratedIssue,
    MigratedJournal,
)
from package import choices as package_choices
from package.models import SPSPkg
from proc import exceptions
from proc.forms import IssueProcAdminModelForm, ProcAdminModelForm
from proc.processed_xml import delete_processed_xml_file, has_processed_xml_file
from publication.api.publication import get_api_data
from tracker import choices as tracker_choices
from tracker.models import UnexpectedEvent, format_traceback


class NoDocumentRecordsToMigrateError(Exception):
    ...


class ArticleProcSaveProcessedXMLError(Exception):
    ...


class Operation(CommonControlField):
    """
    Modelo que registra operações executadas durante o processamento.
    
    Armazena informações sobre operações de processamento, incluindo nome,
    status de conclusão e detalhes da execução (erros, mensagens, etc).
    
    Attributes
    ----------
    name : CharField
        Nome descritivo da operação (ex: 'migrate_document_files').
    completed : BooleanField
        Indica se a operação foi concluída com sucesso.
    detail : JSONField
        Dados estruturados com detalhes da operação (erros, traceback, etc).
    """

    name = models.CharField(
        _("Name"),
        max_length=64,
        null=True,
        blank=True,
    )
    completed = models.BooleanField(null=True, blank=True, default=False)
    detail = models.JSONField(null=True, blank=True)

    base_form_class = ProcAdminModelForm

    panels = [
        FieldPanel("name", read_only=True),
        FieldPanel("created", read_only=True),
        FieldPanel("updated", read_only=True),
        FieldPanel("completed", read_only=True),
        FieldPanel("detail", widget=ReadOnlyPrettyJSONWidget()),
    ]

    class Meta:
        # isso faz com que em InlinePanel mostre do mais recente para o mais antigo
        ordering = ["-updated"]
        indexes = [
            models.Index(fields=["name"]),
        ]

    def __str__(self):
        return f"{self.name} {self.started} {self.finished} {self.completed}"

    @property
    def data(self):
        return dict(
            name=self.name,
            completed=self.completed,
            detail=self.detail,
            created=self.created.isoformat(),
        )

    @property
    def started(self):
        return self.created and self.created.isoformat() or ""

    @property
    def finished(self):
        return self.updated and self.updated.isoformat() or ""

    @classmethod
    def create(cls, user, proc, name):
        """
        Cria um novo registro de operação.
        
        Parameters
        ----------
        user : User
            Usuário que cria a operação.
        proc : BaseProc
            Processo/procedimento associado à operação.
        name : str
            Nome da operação (será truncado para 64 caracteres).
            
        Returns
        -------
        Operation
            Operação criada.
        """
        name = name[:64]
        obj = cls()
        obj.proc = proc
        obj.name = name
        obj.creator = user
        obj.save()
        return obj

    @classmethod
    @transaction.atomic
    def exclude_events(cls, user, proc, name):
        """
        Apaga os eventos de proc registrados a partir da última execução de name.

        Tarefas concorrentes do mesmo proc podem apagar e finalizar os mesmos
        eventos. Para que não se bloqueiem mutuamente (deadlock):

        - o registro de proc é bloqueado: uma exclusão por vez para cada proc;
        - os registros de Operation são bloqueados antes da exclusão, que
          começa pela tabela filha (ex.: IssueProcResult), enquanto
          Operation.finish grava primeiro em Operation.
        """
        # no_key: não impede a criação de registros relacionados a proc
        type(proc).objects.select_for_update(no_key=True, of=("self",)).filter(
            pk=proc.pk
        ).order_by("pk").values_list("pk", flat=True).first()

        item = cls.objects.filter(proc=proc, name=name).order_by("-created").first()
        if not item:
            return
        ids = list(
            cls.objects.filter(proc=proc, created__gte=item.created).values_list(
                "pk", flat=True
            )
        )
        locked_ids = list(
            Operation.objects.select_for_update()
            .filter(pk__in=ids)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        cls.objects.filter(pk__in=locked_ids).delete()

    @classmethod
    def start(
        cls,
        user,
        proc,
        name=None,
    ):
        name = name[:64]
        cls.exclude_events(user, proc, name)
        return cls.create(user, proc, name)

    def finish(
        self,
        user,
        completed=False,
        exception=None,
        message_type=None,
        message=None,
        exc_traceback=None,
        detail=None,
    ):
        """
        Finaliza a operação com os resultados.
        
        Armazena informações sobre o resultado da operação, incluindo
        exceções, traceback e mensagens de status.
        
        Parameters
        ----------
        user : User
            Usuário que finaliza a operação.
        completed : bool
            Indica se a operação foi concluída com sucesso.
        exception : Exception, optional
            Exceção capturada durante a operação.
        message_type : str, optional
            Tipo de mensagem (ex: 'warning', 'error').
        message : str, optional
            Mensagem descritiva do resultado.
        exc_traceback : traceback, optional
            Objeto de traceback da exceção.
        detail : dict, optional
            Dicionário adicional com detalhes.
        """
        detail = detail or {}
        if exception:
            detail["exception_message"] = str(exception)
            detail["exception_type"] = str(type(exception))
        if exc_traceback:
            detail["traceback"] = str(format_traceback(exc_traceback))
        if message_type:
            detail["message_type"] = message_type
        if message:
            detail["message"] = message

        try:
            json.dumps(detail)
        except Exception as exc_detail:
            detail = str(detail)

        self.detail = detail
        self.completed = completed
        self.updated_by = user
        try:
            self.save()
        except Exception:
            try:
                self.detail = sanitize_for_json(detail)
                self.save()
            except Exception:
                self.detail = "Failed to decode detail"
                self.save()

def proc_report_directory_path(instance, filename):
    try:
        subdir = instance.directory_path
        YYYY = instance.report_date[:4]
        return f"archive/{subdir}/proc/{YYYY}/{filename}"
    except AttributeError:
        return f"archive/{filename}"


class ProcReport(CommonControlField):
    """
    Modelo que armazena relatórios de processamento.
    
    Gera e armazena relatórios de processamento de journais, fascículos
    e artigos, permitindo rastreamento histórico das operações.
    
    Attributes
    ----------
    collection : ForeignKey
        Coleção relacionada ao relatório.
    pid : CharField
        Identificador do item (journal, issue ou article).
    task_name : CharField
        Nome da tarefa/operação que gerou o relatório.
    file : FileField
        Arquivo do relatório armazenado.
    report_date : CharField
        Data/identificação do relatório no formato ISO.
    item_type : CharField
        Tipo de item (journal, issue ou article).
    """
    collection = models.ForeignKey(
        Collection, on_delete=models.SET_NULL, null=True, blank=True
    )

    pid = models.CharField(_("PID"), max_length=23, null=True, blank=True)
    task_name = models.CharField(
        _("Procedure name"), max_length=64, null=True, blank=True
    )
    file = models.FileField(upload_to=proc_report_directory_path, null=True, blank=True, max_length=300)
    report_date = models.CharField(
        _("Identification"), max_length=34, null=True, blank=True
    )
    item_type = models.CharField(_("Item type"), max_length=16, null=True, blank=True)

    panel_files = [
        FieldPanel("task_name", read_only=True),
        FieldPanel("report_date", read_only=True),
        FieldPanel("file", read_only=True),
    ]

    def __str__(self):
        collection_acron = self.collection.acron if self.collection else "Unknown"
        return f"{collection_acron} {self.pid} {self.task_name} {self.report_date}"

    class Meta:
        ordering = ["-created"]

        verbose_name = _("Processing report")
        verbose_name_plural = _("Processing reports")
        indexes = [
            models.Index(fields=["item_type"]),
            models.Index(fields=["pid"]),
            models.Index(fields=["task_name"]),
            models.Index(fields=["report_date"]),
        ]

    @staticmethod
    def autocomplete_custom_queryset_filter(search_term):
        return ProcReport.objects.filter(
            Q(pid__icontains=search_term)
            | Q(collection__acron__icontains=search_term)
            | Q(collection__name__icontains=search_term)
            | Q(task_name__icontains=search_term)
            | Q(report_date__icontains=search_term)
        )

    def autocomplete_label(self):
        return str(self)

    def save_file(self, name, content):
        try:
            self.file.delete(save=True)
        except Exception as e:
            pass
        self.file.save(name, ContentFile(content))

    @classmethod
    def get(cls, proc=None, task_name=None, report_date=None):
        if proc and task_name and report_date:
            try:
                return cls.objects.get(
                    collection=proc.collection,
                    pid=proc.pid,
                    task_name=task_name,
                    report_date=report_date,
                )
            except cls.MultipleObjectsReturned:
                return cls.objects.filter(
                    collection=proc.collection,
                    pid=proc.pid,
                    task_name=task_name,
                    report_date=report_date,
                ).first()
        raise ValueError("ProcReport.get requires proc and task_name and report_date")

    @staticmethod
    def get_item_type(pid):
        if len(pid) == 23:
            return "article"
        if len(pid) == 9:
            return "journal"
        return "issue"

    @classmethod
    def create(cls, user, proc, task_name, report_date, file_content, file_extension):
        if proc and task_name and report_date and file_content and file_extension:
            try:
                obj = cls()
                obj.collection = proc.collection
                obj.pid = proc.pid
                obj.task_name = task_name
                obj.item_type = ProcReport.get_item_type(proc.pid)
                obj.report_date = report_date
                obj.creator = user
                obj.save()
                obj.save_file(f"{task_name}{file_extension}", file_content)
                return obj
            except IntegrityError:
                return cls.get(proc, task_name, report_date)
        raise ValueError(
            "ProcReport.create requires proc and task_name and report_date and file_content and file_extension"
        )

    @classmethod
    def create_or_update(
        cls, user, proc, task_name, report_date, file_content, file_extension
    ):
        try:
            obj = cls.get(proc=proc, task_name=task_name, report_date=report_date)
            obj.updated_by = user
            obj.task_name = task_name or obj.task_name
            obj.report_date = report_date or obj.report_date
            obj.save()
            obj.save_file(f"{task_name}{file_extension}", file_content)
        except cls.DoesNotExist:
            obj = cls.create(
                user, proc, task_name, report_date, file_content, file_extension
            )
        return obj

    @property
    def directory_path(self):
        if not self.pid:
            return ""
        pid = self.pid
        if len(self.pid) == 23:
            pid = self.pid[1:]
        collection_acron = self.collection.acron if self.collection else ""
        paths = [collection_acron, pid[:9], pid[9:13], pid[13:17], pid[17:]]
        paths = [path for path in paths if path]
        return os.path.join(*paths)


def problem_report_directory_path(instance, filename):
    return f"problem_reports/{timezone.now():%Y-%m-%d}/{filename}"


class ProblemReport(models.Model):
    """
    Relatório (ZIP com CSVs, no idioma de quem solicitou) dos itens BLOCKED/PENDING de um escopo,
    agrupados por categoria de problema (ver ``proc.problem_report``).

    É temporário: fica obsoleto assim que há correções no sistema. Por
    isso, ao gerar um novo relatório para o mesmo escopo, os anteriores
    são apagados, e relatórios vencidos (``expires_at``) são removidos a
    cada nova geração ou por ``task_delete_expired_problem_reports``.

    O registro é criado assim que o relatório é solicitado; ``status``
    indica em que ponto está (na fila, aguardando o fim da execução da
    migração, gerando, pronto ou erro).
    """

    STATUS_QUEUED = "QUEUED"
    STATUS_WAITING = "WAITING"
    STATUS_GENERATING = "DOING"
    STATUS_DONE = "DONE"
    STATUS_PARTIAL = "PARTIAL"
    STATUS_ERROR = "ERROR"
    STATUS_CHOICES = [
        (STATUS_QUEUED, _("Queued")),
        (STATUS_WAITING, _("Waiting for the migration to finish")),
        (STATUS_GENERATING, _("Generating")),
        (STATUS_DONE, _("Ready")),
        (STATUS_PARTIAL, _("Ready (incomplete)")),
        (STATUS_ERROR, _("Error")),
    ]
    IN_PROGRESS = (STATUS_QUEUED, STATUS_WAITING, STATUS_GENERATING)
    DOWNLOADABLE = (STATUS_DONE, STATUS_PARTIAL)

    created = models.DateTimeField(_("Creation date"), auto_now_add=True)
    updated = models.DateTimeField(_("Last update date"), auto_now=True)
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("Creator"),
        related_name="problem_report_creator",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
    )
    task_name = models.CharField(_("Triggered by"), max_length=128, null=True, blank=True)
    scope_key = models.CharField(max_length=40, db_index=True)
    scope_label = models.CharField(_("Scope"), max_length=255, null=True, blank=True)
    scope = models.JSONField(_("Scope params"), null=True, blank=True)
    item_types = models.CharField(_("Item types"), max_length=64, null=True, blank=True)
    file = models.FileField(
        _("Report file"),
        upload_to=problem_report_directory_path,
        null=True,
        blank=True,
        max_length=300,
    )
    total_items = models.IntegerField(_("Items with problems"), default=0)
    total_categories = models.IntegerField(_("Categories"), default=0)
    stats = models.JSONField(_("Summary"), null=True, blank=True)
    expires_at = models.DateTimeField(_("Expires at"), null=True, blank=True, db_index=True)
    status = models.CharField(
        _("Status"),
        max_length=8,
        choices=STATUS_CHOICES,
        default=STATUS_QUEUED,
        db_index=True,
    )
    error = models.TextField(_("Error"), null=True, blank=True)
    max_items = models.PositiveIntegerField(
        _("Maximum number of items with problems"),
        null=True,
        blank=True,
        help_text=_(
            "Informed by the administrator according to the server capacity; above "
            "it, the report is delivered incomplete with the most recent items"
        ),
    )
    notice = models.TextField(
        _("Notice"),
        null=True,
        blank=True,
        help_text=_("Why the report is incomplete and what it covers"),
    )
    generated_at = models.DateTimeField(_("Generated at"), null=True, blank=True)
    language = models.CharField(
        _("Language"),
        max_length=5,
        choices=[("en", "English"), ("pt", "Português"), ("es", "Español")],
        default="en",
    )

    panels = [
        FieldPanel("status", read_only=True),
        FieldPanel("language", read_only=True),
        FieldPanel("generated_at", read_only=True),
        FieldPanel("max_items", read_only=True),
        FieldPanel("notice", read_only=True),
        FieldPanel("error", read_only=True),
        FieldPanel("scope_label", read_only=True),
        FieldPanel("task_name", read_only=True),
        FieldPanel("item_types", read_only=True),
        FieldPanel("total_items", read_only=True),
        FieldPanel("total_categories", read_only=True),
        FieldPanel("expires_at", read_only=True),
        FieldPanel("stats", widget=ReadOnlyPrettyJSONWidget()),
    ]

    class Meta:
        ordering = ["-created"]
        verbose_name = _("Problem report")
        verbose_name_plural = _("Problem reports")

    def __str__(self):
        return f"{self.scope_label} {self.created:%Y-%m-%d %H:%M} ({self.get_status_display()})"

    @property
    def in_progress(self):
        return self.status in self.IN_PROGRESS

    def download(self):
        """Link para o ZIP com os CSVs (no idioma do relatório)."""
        if self.in_progress:
            return _("(reload the page later)")
        if self.status not in self.DOWNLOADABLE or not self.file:
            return "-"
        return format_html(
            '<a href="{}" download>{} (.zip)</a>', self.file.url, _("Download")
        )

    download.short_description = _("Report file")

    def coverage(self):
        """
        Itens analisados / itens com problema no período (soma dos tipos),
        para deixar claro, na lista, se o relatório cobre tudo.
        """
        coverage = (self.stats or {}).get("coverage") or {}
        if not coverage:
            return "-"
        processed = sum(int(c.get("processed") or 0) for c in coverage.values())
        totals = [c.get("total") for c in coverage.values()]
        if all(isinstance(v, int) for v in totals):
            total = sum(totals)
            percent = f" ({processed * 100 // total}%)" if total else ""
            return f"{processed} / {total}{percent}"
        return f"{processed} / ?"

    coverage.short_description = _("Analyzed / with problems")

    @staticmethod
    def make_scope_key(scope, item_types, language=None):
        # o período de atualização não entra na chave: um relatório mais novo
        # do mesmo escopo torna os anteriores obsoletos, qualquer que seja o
        # período deles
        scope = {
            k: v for k, v in (scope or {}).items() if k not in ("updated_from", "updated_to")
        }
        raw = json.dumps(
            {
                "scope": scope,
                "item_types": sorted(item_types),
                "language": language,
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def make_scope_label(scope, item_types):
        parts = [
            ",".join(scope.get("collection_acron_list") or []) or "all",
            ",".join(scope.get("journal_acron_list") or []),
            str(scope.get("publication_year") or ""),
            scope.get("issue_folder") or "",
        ]
        label = "-".join(p for p in parts if p)
        start, end = scope.get("updated_from"), scope.get("updated_to")
        period = ""
        if start or end:
            # só a data (AAAA-MM-DD) para ficar legível na lista
            period = f" ({(start or '')[:10]}..{(end or '')[:10]})"
        return f"{label} [{','.join(item_types)}]{period}"[:255]

    @staticmethod
    def filename_prefix():
        """``upload-{release da aplicação}-`` (ex.: ``upload-v2.14.0-``)."""
        release = re.sub(r"[^\w.-]+", "_", str(getattr(settings, "VERSION", "") or "")).strip("_")
        return f"upload-{release}-" if release else "upload-"

    @classmethod
    def retention_days(cls):
        return getattr(settings, "PROBLEM_REPORT_RETENTION_DAYS", 15)

    def delete(self, *args, **kwargs):
        try:
            self.file.delete(save=False)
        except Exception:
            pass
        return super().delete(*args, **kwargs)

    @classmethod
    def delete_items(cls, qs):
        total = 0
        for item in qs:
            item.delete()
            total += 1
        return total

    @classmethod
    def delete_expired(cls):
        return cls.delete_items(cls.objects.filter(expires_at__lt=timezone.now()))

    # sugestão inicial do formulário: ~130 MB medidos para 100 mil itens com
    # problema (worker de produção: ~200 MB). O administrador informa o valor
    # adequado à máquina a cada solicitação (fica em ``max_items``).
    DEFAULT_MAX_ITEMS = 100_000

    @classmethod
    def generation_time_limit(cls):
        """Limite (s) de uma geração; acima disso ela é interrompida."""
        return int(getattr(settings, "PROBLEM_REPORT_TIME_LIMIT", 30 * 60))

    @classmethod
    def mark_stale(cls):
        """
        Relatórios em "gerando" além do limite de tempo foram interrompidos
        sem registrar o erro (worker reiniciado, falta de memória, limite
        rígido do celery): marca-os como erro para não ficarem "gerando"
        para sempre.
        """
        limit = timezone.now() - timedelta(seconds=cls.generation_time_limit() + 300)
        return cls.objects.filter(
            status=cls.STATUS_GENERATING, updated__lt=limit
        ).update(
            status=cls.STATUS_ERROR,
            error="Generation was interrupted (time limit or worker restart); generate it again.",
            updated=timezone.now(),
        )

    @classmethod
    def create_request(
        cls,
        scope,
        item_types,
        user=None,
        task_name=None,
        status=None,
        language=None,
        max_items=None,
    ):
        """
        Registra a solicitação (aparece de imediato na lista do admin com
        o status) e retorna o objeto; o conteúdo é gerado por ``run``.

        ``language``: código de idioma (ex.: "pt-br"); se ausente, usa o
        idioma preferido de ``user`` no Wagtail ou o padrão do sistema.

        ``max_items``: quantos itens com problema cabem no relatório,
        informado pelo administrador conforme a capacidade da máquina
        (padrão ``DEFAULT_MAX_ITEMS``). O período pode ser tão antigo quanto
        se queira: o que limita é a quantidade de problemas.
        """
        from proc.problem_report import resolve_language

        now = timezone.now()
        language = resolve_language(language, user)
        return cls.objects.create(
            creator=user,
            task_name=task_name,
            language=language,
            max_items=int(max_items) if max_items else cls.DEFAULT_MAX_ITEMS,
            scope_key=cls.make_scope_key(scope, item_types, language),
            scope_label=cls.make_scope_label(scope, item_types),
            scope=scope,
            item_types=",".join(item_types),
            status=status or cls.STATUS_QUEUED,
            expires_at=now + timedelta(days=cls.retention_days()),
        )

    def set_status(self, status, error=None):
        self.status = status
        if error is not None:
            self.error = error
        self.save(update_fields=["status", "error", "updated"])

    def run(self):
        """
        Gera o conteúdo, marca como pronto, pronto (incompleto) ou erro,
        substitui os relatórios anteriores do mesmo escopo e apaga os
        vencidos.

        O desejável é analisar tudo o que está no período; o limite é a
        capacidade da máquina. Relatório incompleto é melhor que nenhum: a
        coleta para em 80% do limite de tempo (deixando tempo para gravar),
        ao atingir a memória disponível (``memory_limit_mb``) ou
        ``max_items``, e o relatório sai com o que foi obtido — os itens
        atualizados mais recentemente —, com status "pronto (incompleto)" e
        o motivo e a cobertura em ``notice``.
        """
        from proc.problem_report import build_report, memory_limit_mb

        self.set_status(self.STATUS_GENERATING)
        try:
            now = timezone.now()
            item_types = [t for t in (self.item_types or "").split(",") if t]
            fileobj, stats = build_report(
                self.scope or {},
                item_types,
                language=self.language,
                generated_at=now,
                time_budget=self.generation_time_limit() * 0.8,
                max_items=self.max_items or self.DEFAULT_MAX_ITEMS,
                memory_limit=memory_limit_mb(),
            )

            try:
                self.file.delete(save=False)
            except Exception:
                pass
            slug = re.sub(r"[^\w.,-]+", "_", self.scope_label or "")[:100]
            with fileobj:
                self.file.save(
                    f"{self.filename_prefix()}problems-{slug}-{now:%Y%m%dT%H%M%S}-{self.pk}-{self.language}.zip",
                    File(fileobj),
                    save=False,
                )
            self.total_items = stats["total_items"]
            self.total_categories = stats["total_categories"]
            self.stats = stats
            self.generated_at = now
            self.expires_at = now + timedelta(days=self.retention_days())
            self.status = self.STATUS_PARTIAL if stats.get("partial") else self.STATUS_DONE
            self.notice = self.make_notice(stats)
            self.error = None
            self.save()
        except SoftTimeLimitExceeded:
            self.set_status(
                self.STATUS_ERROR,
                error=(
                    f"Generation exceeded {self.generation_time_limit()} s; "
                    "narrow the scope (collection, journal, year) and generate it again."
                ),
            )
            raise
        except Exception as e:
            self.set_status(self.STATUS_ERROR, error=traceback.format_exc()[-5000:])
            raise

        # relatórios anteriores (já concluídos) do mesmo escopo ficaram obsoletos
        self.delete_items(
            ProblemReport.objects.filter(scope_key=self.scope_key, created__lt=self.created)
            .exclude(pk=self.pk)
            .exclude(status__in=self.IN_PROGRESS)
        )
        self.delete_expired()
        self.mark_stale()
        return self

    def make_notice(self, stats):
        """Aviso legível (no idioma do relatório) quando está incompleto."""
        from proc.problem_report import t

        partial = stats.get("partial")
        if not partial:
            return None
        lang = self.language
        lines = [
            f"{t('incomplete', lang)}: {t('partial_' + partial['reason'], lang)}.",
            t("partial_hint", lang) + ".",
        ]
        for item_type, cov in (stats.get("coverage") or {}).items():
            lines.append(
                f"{t('coverage', lang)} ({t('type_' + item_type, lang)}): "
                f"{cov['processed']} {t('of', lang)} {cov['total']}"
            )
        if partial.get("detail"):
            lines.append(partial["detail"])
        return "\n".join(lines)

    @classmethod
    def generate(
        cls,
        scope,
        item_types,
        user=None,
        task_name=None,
        language=None,
        max_items=None,
    ):
        """Solicita e gera imediatamente (usado pelo comando e por testes)."""
        return cls.create_request(
            scope,
            item_types,
            user=user,
            task_name=task_name,
            language=language,
            max_items=max_items,
        ).run()


class JournalProcResult(Operation, Orderable):
    proc = ParentalKey("JournalProc", related_name="journal_proc_result")


class IssueProcResult(Operation, Orderable):
    proc = ParentalKey("IssueProc", related_name="issue_proc_result")


class ArticleProcResult(Operation, Orderable):
    proc = ParentalKey("ArticleProc", related_name="article_proc_result")


class BaseProc(CommonControlField):
    """
    Classe base abstrata para processos de migração e publicação.
    
    Define a estrutura comum para JournalProc, IssueProc e ArticleProc,
    gerenciando status de migração e publicação em websites.
    
    Attributes
    ----------
    collection : ForeignKey
        Coleção SciELO relacionada.
    pid : CharField
        Identificador persistente do item.
    migration_status : CharField
        Status da migração (TODO, DOING, DONE, BLOCKED, etc).
    qa_ws_status : CharField
        Status da publicação no website QA.
    public_ws_status : CharField
        Status da publicação no website público.
    
    Methods
    -------
    get(collection, pid)
        Obtém um processo por collection e pid.
    get_or_create(user, collection, pid)
        Obtém ou cria um processo.
    create(user, collection, pid)
        Cria um novo processo.
    register_classic_website_data(user, collection, pid, data, content_type, force_update)
        Registra dados do website clássico.
    register_pid(user, collection, pid, force_update)
        Registra um PID para migração.
    publish(user, api_publish_callable, website_kind, api_data, force_update, content_type)
        Publica o item em um website específico.
    """

    collection = models.ForeignKey(
        Collection, on_delete=models.SET_NULL, null=True, blank=True
    )

    pid = models.CharField(_("PID"), max_length=23, null=True, blank=True)

    migration_status = models.CharField(
        _("Registration Status"),
        max_length=8,
        choices=tracker_choices.PROGRESS_STATUS,
        default=tracker_choices.PROGRESS_STATUS_TODO,
    )

    qa_ws_status = models.CharField(
        _("QA Website Status"),
        max_length=8,
        choices=tracker_choices.PROGRESS_STATUS,
        default=tracker_choices.PROGRESS_STATUS_TODO,
    )
    public_ws_status = models.CharField(
        _("Public Website Status"),
        max_length=8,
        choices=tracker_choices.PROGRESS_STATUS,
        default=tracker_choices.PROGRESS_STATUS_TODO,
    )

    class Meta:
        abstract = True
        ordering = ["-updated"]

        indexes = [
            models.Index(fields=["pid"]),
        ]

    # MigratedDataClass = MigratedData
    base_form_class = ProcAdminModelForm

    panel_data = [
        FieldPanel("collection"),
        FieldPanel("pid"),
    ]

    panel_status = [
        FieldPanel("migration_status"),
        FieldPanel("qa_ws_status"),
        FieldPanel("public_ws_status"),
    ]
    panel_proc_result = [
        # InlinePanel("proc_result"),
    ]
    # panel_events = [
    #     AutocompletePanel("events"),
    # ]
    edit_handler = TabbedInterface(
        [
            ObjectList(panel_status, heading=_("Status")),
            ObjectList(panel_proc_result, heading=_("Events")),
        ]
    )

    def __unicode__(self):
        return f"{self.collection} {self.pid}"

    def __str__(self):
        return f"{self.collection} {self.pid}"

    def get_publication_status(self, purpose, new_status):
        try:
            enabled = self.collection.websiteconfiguration_set.filter(purpose=purpose).first().enabled
        except AttributeError:
            enabled = False
        if not enabled:
            return tracker_choices.PROGRESS_STATUS_IGNORED
        return new_status

    def set_qa_ws_status(self, new_status):
        new_status = self.get_publication_status("QA", new_status)
        if new_status == self.qa_ws_status:
            return
        self.qa_ws_status = new_status

    def set_public_ws_status(self, new_status):
        new_status = self.get_publication_status("PUBLIC", new_status)
        if new_status == self.public_ws_status:
            return
        self.public_ws_status = new_status

    def propagate_reproc_or_todo_status(self):
        if self.migration_status == tracker_choices.PROGRESS_STATUS_REPROC:
            self.set_qa_ws_status(tracker_choices.PROGRESS_STATUS_REPROC)

        if self.qa_ws_status == tracker_choices.PROGRESS_STATUS_REPROC:
            self.set_public_ws_status(tracker_choices.PROGRESS_STATUS_REPROC)

        self.save()

    @classmethod
    def get(cls, collection, pid):
        if collection and pid:
            return cls.objects.get(collection=collection, pid=pid)
        raise ValueError("BaseProc.get requires collection and pid")

    @classmethod
    def get_or_create(cls, user, collection, pid, **kwargs):
        if collection and pid:
            try:
                return cls.get(collection, pid)
            except cls.DoesNotExist:
                return cls.create(user, collection, pid)
            except cls.MultipleObjectsReturned:
                items = cls.objects.filter(collection=collection, pid=pid).order_by("-created")
                for item in items[1:]:
                    item.delete()
                return items[0]
        raise ValueError(
            f"{cls}.get_or_create requires collection ({collection}) and pid ({pid})"
        )

    @classmethod
    def create(cls, user, collection, pid):
        try:
            obj = cls()
            obj.creator = user
            obj.collection = collection
            obj.pid = pid
            obj.set_public_ws_status(tracker_choices.PROGRESS_STATUS_TODO)
            obj.save()
            return obj
        except IntegrityError:
            return cls.get(collection, pid)

    def start(self, user, name):
        # self.save()
        # operation = Operation.start(user, name)
        # self.operations.add(operation)
        # return operation
        return self.ProcResult.start(user, self, name)

    @property
    def data(self):
        return {
            "migration_status": self.migration_status,
            "created": self.created.isoformat(),
            "updated": self.updated.isoformat(),
        }

    @classmethod
    def register_classic_website_data(
        cls,
        user,
        collection,
        pid,
        data,
        content_type,
        force_update=False,
    ):
        try:
            obj = None
            operation = None
            detail = {
                "collection": collection.acron,
                "pid": pid,
                "had_data": bool(data),
            }
            obj = cls.get_or_create(user, collection, pid)
            if not force_update and not obj.has_new_classic_website_data(data):
                # dados inalterados: mantém migration_status, inclusive o
                # definido pelo usuário na interface administrativa
                return obj

            operation = obj.start(user, f"get data from classic website {pid}")
            # não há dados do site clássico: add_migration_status define DONE
            nothing_to_migrate = not data
            # proc concluído sem migrated_data (ex.: criado a partir do core);
            # com data, add_migration_status define o status a partir do
            # migrated_data (ex.: TODO, para migrar os dados do site clássico)
            done_without_migrated_data = (
                obj.migration_status == tracker_choices.PROGRESS_STATUS_DONE
                and not obj.migrated_data
            )
            if data:
                obj.migrated_data = cls.MigratedDataClass.register_classic_website_data(
                    user,
                    collection,
                    pid,
                    data,
                    content_type,
                    force_update,
                )
            obj.add_migration_status(data)
            detail.update({
                "nothing_to_migrate": nothing_to_migrate,
                "done_without_migrated_data": done_without_migrated_data,
                "migration_status": obj.migration_status,
                "data": getattr(obj.migrated_data, "data", None),
            })
            obj.save()
            operation.finish(
                user,
                completed=(
                    obj.migration_status == tracker_choices.PROGRESS_STATUS_DONE
                    or obj.migration_status in tracker_choices.PROGRESS_STATUS_REGULAR_TODO
                ),
                message=None,
                detail=detail,
            )
            return obj
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            if obj:
                # registra a falha no proc: BLOCKED aguarda ação do usuário
                obj.migration_status = tracker_choices.PROGRESS_STATUS_BLOCKED
                try:
                    obj.save()
                except Exception:
                    pass
            if operation:
                operation.finish(user, exc_traceback=exc_traceback, exception=e)
            else:
                UnexpectedEvent.create(
                    action="proc.BaseProc.register_classic_website_data",
                    item=pid,
                    e=e,
                    exc_traceback=exc_traceback,
                    detail={
                        "collection": collection.acron,
                    },
                )
            return obj

    def has_new_classic_website_data(self, data):
        """
        Indica se ``data`` (registro do site clássico) difere dos dados já
        registrados em ``migrated_data``.

        ``data`` é normalizado como JSON antes da comparação, pois é assim
        que fica armazenado em ``migrated_data.data`` (ex.: tuplas viram
        listas).
        """
        if not data:
            return False
        try:
            current = self.migrated_data.data
        except AttributeError:
            return True
        try:
            data = json.loads(json.dumps(data))
        except (TypeError, ValueError):
            return True
        return current != data

    def add_migration_status(self, data):
        """
        Define o migration_status do proc após o registro de dados novos ou
        alterados do site clássico (``data``).

        - adota o status do Migrated* (``migrated_data.migration_status``),
          que indica se os dados estão prontos para serem consumidos (TODO)
          ou se aguardam ação do usuário (PENDING, IGNORED)
        - BLOCKED, se há ``data``, mas não foi possível registrar
          ``migrated_data``
        - DONE, se não há ``data`` e não há ``migrated_data``

        Não salva o proc; cabe ao chamador fazê-lo.
        """
        if data and self.migrated_data:
            self.migration_status = self.migrated_data.migration_status
            return
        if data:
            # houve alguma falha por não ter conseguido gerar self.migrated_data
            self.migration_status = tracker_choices.PROGRESS_STATUS_BLOCKED
            return
        # não há dados no site clássico e não há migrated_data: não há o que migrar
        self.migration_status = tracker_choices.PROGRESS_STATUS_DONE
        return

    def _get_classic_website_id_file(self, classic_website):
        """
        Retorna o ClassicIdFile da base do site clássico
        correspondente ao tipo de processo (title, issue).
        """
        raise NotImplementedError

    def get_migrated_data(self, user):
        """
        Retorna os dados migrados (migrated_data.data).

        Caso ainda não exista migrated_data (registro não foi obtido da
        base do site clássico), tenta obtê-lo novamente da base do site
        clássico. Se não encontrar, lança ValueError.
        """
        if self.migrated_data and self.migrated_data.data:
            return self.migrated_data.data

        classic_website = get_classic_website(self.collection.acron)
        if classic_website:
            # get() lê só PID e data de cada registro e retorna a última
            # ocorrência do pid; o JSON é montado só para o item encontrado
            item = self._get_classic_website_id_file(classic_website).get(self.pid)
            if item:
                obj = self.register_classic_website_data(
                    user,
                    self.collection,
                    self.pid,
                    item.data,
                    self.CLASSIC_WEBSITE_CONTENT_TYPE,
                    force_update=True,
                )
                if obj:
                    self.refresh_from_db()

        if self.migrated_data and self.migrated_data.data:
            return self.migrated_data.data
        raise ValueError(
            f"{type(self).__name__} {self} ({self.collection.acron} {self.pid}) "
            "has no migrated data. Check if the record exists in the classic website database."
        )

    @classmethod
    def register_pid(
        cls,
        user,
        collection,
        pid,
        force_update=False,
    ):
        try:
            operation = None
            obj = cls.get_or_create(user, collection, pid)
            operation = obj.start(user, f"register {pid}")
            if obj.migrated_data and obj.migrated_data.data:
                operation.finish(user, completed=False, message="migrated")
            else:
                obj.migration_status = tracker_choices.PROGRESS_STATUS_PENDING
                obj.save()
                operation.finish(user, completed=True, message="to be migrated")
            return obj
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            if operation:
                operation.finish(user, exc_traceback=exc_traceback, exception=e)
            else:
                UnexpectedEvent.create(
                    e=e,
                    exc_traceback=exc_traceback,
                    detail={
                        "task": "proc.BaseProc.register_pid",
                        "username": user.username,
                        "collection": collection.acron,
                        "pid": pid,
                    },
                )

    @classmethod
    def filter_by_status(cls, STATUS):
        return (
            Q(migration_status__in=STATUS)
            | Q(qa_ws_status__in=STATUS)
            | Q(public_ws_status__in=STATUS)
        )

    @classmethod
    def items_to_process_info(cls, items):
        return items.values(
            "migration_status", "qa_ws_status", "public_ws_status"
        ).annotate(total=Count("id"))

    @classmethod
    def items_to_process(cls, collection, content_type, params, force_update):
        """
        Obtém itens prontos para processar.
        
        Filtra itens baseado no status de processamento, retornando aqueles
        que estão em status TODO ou REPROC (ou FORCE_UPDATE se force_update=True).
        
        Parameters
        ----------
        collection : Collection
            Coleção a filtrar.
        content_type : str
            Tipo de conteúdo a processar.
        params : dict
            Parâmetros adicionais de filtro.
        force_update : bool
            Se True, inclui itens em status DONE para reprocessamento.
            
        Returns
        -------
        QuerySet
            Itens prontos para processar.
        """
        STATUS = tracker_choices.PROGRESS_STATUS_REGULAR_TODO
        if force_update:
            STATUS = tracker_choices.PROGRESS_STATUS_FORCE_UPDATE

        if params is None:
            params = {}

        q = cls.filter_by_status(STATUS)

        return cls.objects.filter(
            q,
            collection=collection,
            **params,
        )

    @classmethod
    def items_to_register(cls, collection, content_type, force_update):
        """
        Muda o migration_status de REPROC para TODO
        E se force_update = True, muda o migration_status de DONE para TODO
        """
        params = dict(
            collection=collection,
            migrated_data__content_type=content_type,
        )
        if content_type == "article":
            params["sps_pkg__pid_v3__isnull"] = False
        q = Q(migration_status=tracker_choices.PROGRESS_STATUS_REPROC)
        if force_update:
            q |= (
                Q(migration_status=tracker_choices.PROGRESS_STATUS_DONE)
                | Q(migration_status=tracker_choices.PROGRESS_STATUS_PENDING)
                | Q(migration_status=tracker_choices.PROGRESS_STATUS_BLOCKED)
            )

        cls.objects.filter(
            q,
            **params,
        ).update(migration_status=tracker_choices.PROGRESS_STATUS_TODO)

        # seleciona os registros MigratedData
        return cls.objects.filter(
            migration_status=tracker_choices.PROGRESS_STATUS_TODO,
            **params,
        )

    def create_or_update_item(
        self,
        user,
        force_update,
        callable_register_data,
        **kwargs,
    ):
        try:
            operation = None
            try:
                item_name = self.migrated_data.content_type
            except AttributeError:
                item_name = ""
            operation = self.start(user, f"create or update {item_name}")
            registered = callable_register_data(user, self, force_update, **kwargs)
            operation.finish(
                user,
                completed=(
                    self.migration_status == tracker_choices.PROGRESS_STATUS_DONE
                ),
                detail=registered and registered.data,
            )
            return registered
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            self.migration_status = tracker_choices.PROGRESS_STATUS_BLOCKED
            self.save()
            if operation:
                operation.finish(user, exc_traceback=exc_traceback, exception=e)
            else:
                params = dict(
                    user=user,
                    force_update=force_update,
                    callable_register_data=callable_register_data,
                )
                UnexpectedEvent.create(
                    e=e,
                    exc_traceback=exc_traceback,
                    detail=str(params),
                )

    @classmethod
    def items_to_publish_on_qa(cls, content_type, force_update=None, params=None):
        """
        Obtém itens prontos para publicar no website QA.
        
        Filtra itens que completaram a migração e estão prontos para
        publicação no website QA.
        
        Parameters
        ----------
        content_type : str
            Tipo de conteúdo ('journal', 'issue', 'article').
        force_update : bool, optional
            Se True, inclui itens já publicados para reprocessamento.
        params : dict, optional
            Parâmetros adicionais de filtro.
            
        Returns
        -------
        QuerySet
            Itens prontos para publicação em QA.
        """
        params = params or {}
        params["migrated_data__content_type"] = content_type
        params["migration_status"] = tracker_choices.PROGRESS_STATUS_DONE
        if content_type == "article":
            params["sps_pkg__pid_v3__isnull"] = False
        params["collection__websiteconfiguration__purpose"] = "QA"
        params["collection__websiteconfiguration__enabled"] = True

        q = Q(qa_ws_status=tracker_choices.PROGRESS_STATUS_REPROC)
        if force_update:
            q |= (
                Q(qa_ws_status=tracker_choices.PROGRESS_STATUS_DONE)
                | Q(qa_ws_status=tracker_choices.PROGRESS_STATUS_PENDING)
                | Q(qa_ws_status=tracker_choices.PROGRESS_STATUS_BLOCKED)
            )

        cls.objects.filter(q, **params).update(
            qa_ws_status=tracker_choices.PROGRESS_STATUS_TODO
        )
        items = cls.objects.filter(
            qa_ws_status=tracker_choices.PROGRESS_STATUS_TODO, **params
        )
        # seleciona itens para publicar em produção
        return items

    def publish(
        self,
        user,
        api_publish_callable,
        website_kind=None,
        api_data=None,
        force_update=None,
        content_type=None,
    ):
        """
        Publica o item em um website específico.
        
        Coordena a publicação do item (journal, issue ou article) em um
        website específico (QA ou Público), atualizando o status e
        capturando erros.
        
        Parameters
        ----------
        user : User
            Usuário que executa a publicação.
        api_publish_callable : callable
            Função que faz a chamada à API de publicação.
        website_kind : str, optional
            Tipo de website ('qa' ou 'public'). Padrão: 'qa'.
        api_data : dict, optional
            Dados da API para publicação. Se None, é obtido via get_api_data().
        force_update : bool, optional
            Se True, força a publicação mesmo já publicado.
        content_type : str, optional
            Tipo de conteúdo ('journal', 'issue', 'article').
            
        Returns
        -------
        dict
            Resposta da publicação contendo status, detalhes e possíveis erros.
        """
        try:
            website_kind = website_kind or collection_choices.QA
            detail = {
                "website_kind": website_kind,
                "force_update": force_update,
            }
            resp = {}
            operation = None
            operation = self.start(
                user, f"publish {content_type} {self} on {website_kind}"
            )

            if not content_type:
                try:
                    content_type = self.migrated_data.content_type
                except AttributeError:
                    raise Exception("*Proc.publish requires content_type parameter")

            doit = force_update
            if not force_update:
                if website_kind == collection_choices.QA:
                    detail["qa_ws_status"] = self.qa_ws_status
                    doit = True
                else:
                    detail["public_ws_status"] = self.public_ws_status
                    if content_type == "article" and (
                        not self.sps_pkg or not self.sps_pkg.registered_in_core
                    ):
                        detail["registered_in_core"] = self.sps_pkg.registered_in_core
                        doit = False
                    else:
                        doit = True

            detail["doit"] = doit

            if not doit:
                # logging.info(f"Skip publish on {website_kind} {self.pid}")
                operation.finish(user, completed=True, detail=detail)
                resp.update(detail)
                resp["completed"] = True
                return resp

            if website_kind == collection_choices.QA:
                self.set_qa_ws_status(tracker_choices.PROGRESS_STATUS_DOING)
                self.set_public_ws_status(tracker_choices.PROGRESS_STATUS_TODO)
            else:
                self.set_public_ws_status(tracker_choices.PROGRESS_STATUS_DOING)
            self.save()

            api_data = api_data or get_api_data(
                self.collection, content_type, website_kind
            )
            if api_data.get("error"):
                resp.update(api_data)
            else:
                response = api_publish_callable(self, api_data)
                resp.update(response)

            completed = bool(resp.get("result") == "OK")
            self.update_publication_stage(website_kind, completed)
            resp.update(detail)
            operation.finish(user, completed=completed, detail=resp)
            resp["completed"] = completed
            return resp
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            if website_kind == collection_choices.QA:
                self.set_qa_ws_status(tracker_choices.PROGRESS_STATUS_BLOCKED)
            else:
                self.set_public_ws_status(tracker_choices.PROGRESS_STATUS_BLOCKED)
            self.save()
            if operation:
                operation.finish(
                    user,
                    exc_traceback=exc_traceback,
                    exception=e,
                    detail=resp,
                )
            resp.update(detail)
            resp["error_type"] = str(type(e))
            resp["error_message"] = str(e)
            return resp

    @classmethod
    def select_items_to_process(cls, collection, status, params=None):
        """
        Retorna os ids dos itens da coleção com algum status em ``status``
        (ex.: ["BLOCKED", "TODO"] seleciona apenas estes):

        - migration_status em ``status`` (a migrar), ou
        - já migrados (DONE) com qa_ws_status ou public_ws_status em
          ``status`` (a publicar)

        A decisão de migrar e de publicar é tomada por item, no momento do
        processamento, com os status atuais (``migration_status in status``
        e ``get_status_to_publish``), pois a migração altera os status de
        publicação (ex.: deixa qa_ws_status=TODO).

        Na rotina (``status`` padrão: TODO, REPROC), PENDING e BLOCKED não
        são selecionados: indicam que o usuário deve agir. Voltam a ser
        selecionados quando os dados do site clássico mudam (em
        ``register_classic_website_data``, o proc adota o status do
        Migrated*: TODO se os dados forem legíveis), quando o usuário os
        marca como REPROC ou quando a tarefa é executada com
        ``status=["BLOCKED"]``/``["PENDING"]``.
        """
        to_publish = Q(qa_ws_status__in=status) | Q(public_ws_status__in=status)
        return set(
            cls.objects.filter(
                Q(migration_status__in=status)
                | (to_publish & Q(migration_status=tracker_choices.PROGRESS_STATUS_DONE)),
                collection=collection,
                **(params or {}),
            ).values_list("id", flat=True)
        )

    @staticmethod
    def get_status_to_publish(status, migrated):
        """
        Status de qa_ws_status/public_ws_status a publicar.

        Somente os de ``status``; se o item acabou de ser migrado, também
        os pendentes (TODO/REPROC), pois a migração bem-sucedida deixa
        qa_ws_status=TODO (ex.: status=["BLOCKED"] migra o bloqueado e o
        publica na mesma execução). DONE só é republicado se solicitado.
        """
        if not migrated:
            return list(status)
        return list(set(status) | set(tracker_choices.PROGRESS_STATUS_REGULAR_TODO))

    @classmethod
    def fix_publication_status(cls, collection):
        """
        Ajusta qa_ws_status / public_ws_status dos itens desta classe
        (JournalProc, IssueProc ou ArticleProc) da coleção conforme haja
        WebSiteConfiguration habilitada para cada purpose (QA/PUBLIC):
        sem website, TODO → IGNORED; com website, IGNORED → TODO.
        """
        field_map = {
            collection_choices.QA: "qa_ws_status",
            collection_choices.PUBLIC: "public_ws_status",
        }
        enabled_purposes = set(
            WebSiteConfiguration.objects.filter(
                collection=collection, enabled=True
            ).values_list("purpose", flat=True)
        )
        for purpose, field in field_map.items():
            if purpose in enabled_purposes:
                from_status = tracker_choices.PROGRESS_STATUS_IGNORED
                to_status = tracker_choices.PROGRESS_STATUS_TODO
            else:
                from_status = tracker_choices.PROGRESS_STATUS_TODO
                to_status = tracker_choices.PROGRESS_STATUS_IGNORED
            cls.objects.filter(
                collection=collection, **{field: from_status}
            ).update(**{field: to_status})

    def publish_on_websites(
        self,
        user,
        api_publish_callable,
        content_type,
        qa_api_data,
        public_api_data,
        status,
        force_update=False,
    ):
        """
        Publica o item em sequência: primeiro no QA e, somente se o QA
        estiver concluído (DONE) ou não for usado (IGNORED), no PUBLIC.

        Publica em cada website somente se o status correspondente estiver
        em ``status``. Retorna um dicionário com o resultado por website.
        """
        result = {}
        websites = (
            (collection_choices.QA, qa_api_data, "qa_ws_status"),
            (collection_choices.PUBLIC, public_api_data, "public_ws_status"),
        )
        for website_kind, api_data, status_field in websites:
            current_status = getattr(self, status_field)
            if not api_data or api_data.get("error"):
                result[website_kind] = {"skipped": "missing api data"}
                continue
            if current_status not in status:
                result[website_kind] = {"skipped": f"{status_field}={current_status}"}
                continue
            if website_kind == collection_choices.PUBLIC and self.qa_ws_status not in (
                tracker_choices.PROGRESS_STATUS_DONE,
                tracker_choices.PROGRESS_STATUS_IGNORED,
            ):
                result[website_kind] = {"skipped": f"qa_ws_status={self.qa_ws_status}"}
                continue
            response = self.publish(
                user,
                api_publish_callable,
                content_type=content_type,
                website_kind=website_kind,
                api_data=api_data,
                force_update=force_update,
            )
            result[website_kind] = {
                "completed": response.get("completed"),
                status_field: getattr(self, status_field),
            }
            if not response.get("completed"):
                result[website_kind]["response"] = response
        return result

    def update_publication_stage(self, website_kind, completed):
        """
        Atualiza o estágio de publicação após publicar em um website.
        
        Define o novo status após publicação: DONE se bem-sucedido,
        REPROC se houver falhas.
        
        Parameters
        ----------
        website_kind : str
            Tipo de website ('qa' ou 'public').
        completed : bool
            Indica se a publicação foi bem-sucedida.
        """
        if completed:
            status = tracker_choices.PROGRESS_STATUS_DONE
        else:
            status = tracker_choices.PROGRESS_STATUS_REPROC

        if website_kind == collection_choices.QA:
            self.qa_ws_status = status
            self.save()
        else:
            self.public_ws_status = status
            self.save()

    @classmethod
    def items_to_publish(
        cls,
        website_kind,
        content_type,
        collection=None,
        force_update=None,
        params=None,
    ):
        params = params or {}
        if collection:
            params["collection"] = collection

        if website_kind == collection_choices.QA:
            return cls.items_to_publish_on_qa(content_type, force_update, params)
        return cls.items_to_publish_on_public(content_type, force_update, params)

    @classmethod
    def items_to_publish_on_public(cls, content_type, force_update=None, params=None):
        params = params or {}
        params["migrated_data__content_type"] = content_type
        params["qa_ws_status"] = tracker_choices.PROGRESS_STATUS_DONE
        if content_type == "article":
            params["sps_pkg_status__isnull"] = False
            params["sps_pkg__pid_v3__isnull"] = False
            params["sps_pkg__registered_in_core"] = True
        params["collection__websiteconfiguration__purpose"] = "PUBLIC"
        params["collection__websiteconfiguration__enabled"] = True

        q = Q(public_ws_status=tracker_choices.PROGRESS_STATUS_REPROC)

        if force_update:
            q |= (
                Q(public_ws_status=tracker_choices.PROGRESS_STATUS_DONE)
                | Q(public_ws_status=tracker_choices.PROGRESS_STATUS_PENDING)
                | Q(public_ws_status=tracker_choices.PROGRESS_STATUS_BLOCKED)
            )

        cls.objects.filter(q, **params).update(
            public_ws_status=tracker_choices.PROGRESS_STATUS_TODO
        )

        items = cls.objects.filter(
            public_ws_status=tracker_choices.PROGRESS_STATUS_TODO, **params
        )
        # seleciona itens para publicar em produção
        return items


class JournalProc(BaseProc, ClusterableModel):
    """
    Modelo para processar periódicos na migração.
    
    Gerencia o status de migração e publicação de periódicos,
    armazenando informações sobre o periódico e seus fascículos.
    
    Attributes
    ----------
    migrated_data : ForeignKey
        Referência aos dados migrados do periódico (MigratedJournal).
    acron : CharField
        Acrônimo do periódico.
    title : CharField
        Título completo do periódico.
    availability_status : CharField
        Status de disponibilidade do periódico.
    journal : ForeignKey
        Referência ao objeto Journal após migração.
    
    Methods
    -------
    update(user, migration_status, journal, acron, title, availability_status)
        Atualiza os dados do periódico.
    issues_with_modified_articles()
        Itera sobre fascículos que têm artigos modificados.
    """

    migrated_data = models.ForeignKey(
        MigratedJournal, on_delete=models.SET_NULL, null=True, blank=True
    )

    acron = models.CharField(_("Acronym"), max_length=25, null=True, blank=True)
    title = models.CharField(_("Title"), max_length=128, null=True, blank=True)
    availability_status = models.CharField(
        _("Availability Status"),
        max_length=10,
        null=True,
        blank=True,
        choices=JOURNAL_AVAILABILTY_STATUS,
    )
    journal = models.ForeignKey(Journal, on_delete=models.SET_NULL, null=True)

    ProcResult = JournalProcResult
    base_form_class = ProcAdminModelForm

    panel_data = BaseProc.panel_data + [
        AutocompletePanel("journal"),
        FieldPanel("acron"),
    ]
    panel_proc_result = [
        InlinePanel("journal_proc_result", label=_("Event newest to oldest")),
    ]
    MigratedDataClass = MigratedJournal
    CLASSIC_WEBSITE_CONTENT_TYPE = "journal"

    def _get_classic_website_id_file(self, classic_website):
        return classic_website.get_journals_id_file()

    edit_handler = TabbedInterface(
        [
            ObjectList(BaseProc.panel_status, heading=_("Status")),
            ObjectList(panel_data, heading=_("Data")),
            ObjectList(panel_proc_result, heading=_("Events")),
        ]
    )

    class Meta:
        ordering = ["-updated"]
        indexes = [
            models.Index(fields=["acron"]),
        ]

    def __unicode__(self):
        collection_name = self.collection.name if self.collection else "Unknown"
        if self.acron:
            return f"{self.acron} ({collection_name})"
        return f"{self.pid} ({collection_name})"

    def __str__(self):
        collection_name = self.collection.name if self.collection else "Unknown"
        if self.acron:
            return f"{self.acron} ({collection_name})"
        return f"{self.pid} ({collection_name})"

    @staticmethod
    def autocomplete_custom_queryset_filter(search_term):
        return JournalProc.objects.filter(acron__icontains=search_term)

    def autocomplete_label(self):
        return f"{self.acron} ({self.collection})"

    def update(
        self,
        user=None,
        migration_status=None,
        journal=None,
        acron=None,
        title=None,
        availability_status=None,
        force_update=None,
    ):
        try:
            self.updated_by = user
            self.journal = journal or self.journal
            self.acron = acron or self.acron
            self.title = title or self.title
            self.availability_status = availability_status or self.availability_status

            self.migration_status = migration_status or self.migration_status
            self.set_qa_ws_status(tracker_choices.PROGRESS_STATUS_TODO)
            self.save()
            if self.journal:
                # Journal.journal_acron fica vazio se o acrônimo varia por coleção
                self.journal.update_journal_acron()
        except Exception as e:
            raise exceptions.JournalProcUpdateError(
                _("Unable to update journal {} {} {} {}").format(
                    self.collection, acron, type(e), e
                )
            )

    def issues_with_modified_articles(self):
        for item in JournalAcronIdFile.issues_with_modified_articles(
            collection=self.collection, journal_acron=self.acron
        ):
            yield from IssueProc.objects.filter(
                collection=self.collection,
                journal_proc=self,
                issue_folder=item["issue_folder"],
            )

    @classmethod
    def select_items_to_process(
        cls, collection, status, params=None, include_core_sync_demand=False
    ):
        """
        Como ``BaseProc.select_items_to_process`` e, se
        ``include_core_sync_demand``, também os periódicos com demanda de
        sincronização com o core (``journal.core_synchronized=False``).

        ``core_synchronized=True`` significa que não há demanda: os dados
        estão atualizados (vieram da migração do site clássico, por ora os
        mais atuais, ou do core). ``False`` (padrão) indica demanda, por
        exemplo, periódicos de coleções sem site clássico ou cuja coleta do
        core não foi concluída.

        A demanda não inclui BLOCKED, PENDING e IGNORED, que aguardam ação
        do usuário (ver ``needs_core_sync``).
        """
        ids = super().select_items_to_process(collection, status, params)
        if include_core_sync_demand:
            ids |= set(
                cls.objects.filter(
                    collection=collection,
                    journal__core_synchronized=False,
                    **(params or {}),
                )
                .exclude(
                    migration_status__in=(
                        tracker_choices.PROGRESS_STATUS_BLOCKED,
                        tracker_choices.PROGRESS_STATUS_PENDING,
                        tracker_choices.PROGRESS_STATUS_IGNORED,
                    )
                )
                .values_list("id", flat=True)
            )
        return ids

    @property
    def needs_core_sync(self):
        """Indica demanda de sincronização com o core."""
        return bool(self.journal) and not self.journal.core_synchronized

    @classmethod
    def journals_with_modified_articles(cls, collection=None, journal_acron=None):
        for item in JournalAcronIdFile.journals_with_modified_articles(
            collection=collection, journal_acron=journal_acron
        ):
            yield from JournalProc.objects.filter(
                collection=item.collection,
                acron=item.journal_acron,
            )

    @classmethod
    def select_items(
        cls,
        collection_acron_list=None,
        journal_acron_list=None,
        has_issue_proc=None,
    ):  
        collection_acron_list = collection_acron_list or []
        journal_acron_list = journal_acron_list or []

        params = {}
        if collection_acron_list:
            params["collection__acron__in"] = collection_acron_list
        if journal_acron_list:
            params["acron__in"] = journal_acron_list
        if has_issue_proc:
            params["issueproc__isnull"] = False
        return cls.objects.filter(
            **params,
        )

    @property
    def completeness(self):
        return {
            "core_synchronized": self.journal.core_synchronized,
            "missing_fields": self.journal.missing_fields,
        }

    @property
    def issn_print(self):
        return self.journal and self.journal.issn_print

    @property
    def issn_electronic(self):
        return self.journal and self.journal.issn_electronic

    @classmethod
    def get_total_status(cls, journal_proc_id):
        items = []
        for item in cls.objects.filter(id=journal_proc_id).values(
            "migration_status",
            "qa_ws_status",
            "public_ws_status"
        ).annotate(
            total=Count("id"),
        ).order_by("-total"):
            total = item.pop("total")
            items.append({"total": total, "status": item})
        return items

    @property
    def journal_history(self):
        return JournalHistory.objects.filter(
            journal_collection__collection=self.collection,
            journal_collection__journal=self.journal,
        )


################################################
class IssueGetOrCreateError(Exception): ...


class IssueProcGetOrCreateError(Exception): ...


class IssueEventCreateError(Exception): ...


class IssueEventReportCreateError(Exception): ...


def modified_date(file_path):
    s = os.stat(file_path)
    return datetime.fromtimestamp(s.st_mtime)


def is_out_of_date(file_path, file_date):
    if not file_date:
        return True
    return file_date.isoformat() < modified_date(file_path).isoformat()


class IssueProc(BaseProc, ClusterableModel):
    """
    Modelo para processar fascículos na migração.
    
    Gerencia a migração de fascículos, incluindo seus arquivos,
    registros de documentos e status de publicação.
    
    Attributes
    ----------
    migrated_data : ForeignKey
        Referência aos dados migrados do fascículo (MigratedIssue).
    journal_proc : ForeignKey
        Referência ao JournalProc do periódico.
    issue : ForeignKey
        Referência ao objeto Issue após migração.
    issue_folder : CharField
        Nome da pasta do fascículo no repositório de migração.
    issue_files : ManyToManyField
        Arquivos migrados associados ao fascículo.
    files_status : CharField
        Status da migração de arquivos do fascículo.
    docs_status : CharField
        Status da migração dos registros de documentos (artigos).
    
    Methods
    -------
    migrate_document_files(user, force_update, migrate_issue_files_function)
        Migra os arquivos do fascículo.
    migrate_document_records(user, force_update)
        Migra os registros de documentos (artigos) do fascículo.
    """

    migrated_data = models.ForeignKey(
        MigratedIssue, on_delete=models.SET_NULL, null=True, blank=True
    )

    def __unicode__(self):
        if self.journal_proc:
            return f"{self.journal_proc.acron} {self.issue_folder} ({self.collection})"
        return f"{self.pid} ({self.collection})"
    
    def __str__(self):
        if self.journal_proc:
            return f"{self.journal_proc.acron} {self.issue_folder} ({self.collection})"
        return f"{self.pid} ({self.collection})"
    
    journal_proc = models.ForeignKey(
        JournalProc, on_delete=models.SET_NULL, null=True, blank=True
    )
    issue = models.ForeignKey(Issue, on_delete=models.SET_NULL, null=True)
    issue_folder = models.CharField(
        _("Issue Folder"), max_length=23, null=False, blank=False
    )
    issue_files = models.ManyToManyField(MigratedFile)
    files_status = models.CharField(
        _("Files migration status"),
        max_length=8,
        choices=tracker_choices.PROGRESS_STATUS,
        default=tracker_choices.PROGRESS_STATUS_TODO,
    )

    # situacao dos registros de documentos
    docs_status = models.CharField(
        _("Document records migration status"),
        max_length=8,
        choices=tracker_choices.PROGRESS_STATUS,
        default=tracker_choices.PROGRESS_STATUS_TODO,
    )
    MigratedDataClass = MigratedIssue
    CLASSIC_WEBSITE_CONTENT_TYPE = "issue"

    def _get_classic_website_id_file(self, classic_website):
        return classic_website.get_issues_id_file()

    base_form_class = IssueProcAdminModelForm
    ProcResult = IssueProcResult

    panel_status = [
        FieldPanel("migration_status"),
        FieldPanel("files_status"),
        FieldPanel("docs_status"),
        FieldPanel("qa_ws_status"),
        FieldPanel("public_ws_status"),
    ]
    # panel_files = [
    #     AutocompletePanel("issue_files"),
    # ]
    panel_proc_result = [
        InlinePanel("issue_proc_result", label=_("Event newest to oldest")),
    ]
    panel_data = BaseProc.panel_data + [
        AutocompletePanel("journal_proc"),
        AutocompletePanel("issue"),
    ]
    edit_handler = TabbedInterface(
        [
            ObjectList(panel_status, heading=_("Status")),
            ObjectList(panel_data, heading=_("Data")),
            ObjectList(panel_proc_result, heading=_("Events")),
        ]
    )

    @staticmethod
    def create_from_journal_proc_and_issue(user, journal_proc, issue, pid):
        """
        Cria IssueProc com o PID do fascículo obtido do core.

        O PID do fascículo não é montado pelo Upload.

        Raises:
            IssuePidNotFoundError: pid não informado
        """
        if not pid:
            raise exceptions.IssuePidNotFoundError(
                issue,
                [journal_proc.collection and journal_proc.collection.acron],
            )
        issue_proc = IssueProc.get_or_create(
            user,
            journal_proc.collection,
            pid=pid,
        )
        issue_proc.issue = issue
        issue_proc.journal_proc = journal_proc
        issue_proc.save()
        return issue_proc

    def propagate_reproc_or_todo_status(self):
        # Propaga status para QA e Public WS
        if self.migration_status == tracker_choices.PROGRESS_STATUS_REPROC:
            self.set_qa_ws_status(tracker_choices.PROGRESS_STATUS_REPROC)

        if self.qa_ws_status == tracker_choices.PROGRESS_STATUS_REPROC:
            self.set_public_ws_status(tracker_choices.PROGRESS_STATUS_REPROC)

        # Otimiza a atualização de ArticleProc para docs_status
        if self.docs_status == tracker_choices.PROGRESS_STATUS_REPROC or self.files_status == tracker_choices.PROGRESS_STATUS_REPROC:
            # Atualiza diretamente os artigos relacionados em massa

            valid_qa_publication_status = self.get_publication_status("QA", tracker_choices.PROGRESS_STATUS_REPROC)
            valid_public_publication_status = self.get_publication_status("PUBLIC", tracker_choices.PROGRESS_STATUS_REPROC)

            qs = ArticleProc.objects.filter(issue_proc=self)
            qs.update(
                xml_status=tracker_choices.PROGRESS_STATUS_REPROC,
                sps_pkg_status=tracker_choices.PROGRESS_STATUS_REPROC,  # Propaga status de xml para sps_pkg
                migration_status=tracker_choices.PROGRESS_STATUS_REPROC,  # Propaga status de sps_pkg para migration
            )
            qs.exclude(
                qa_ws_status=valid_qa_publication_status,
            ).update(
                qa_ws_status=valid_qa_publication_status,
            )
            qs.exclude(
                public_ws_status=valid_public_publication_status,
            ).update(
                public_ws_status=valid_public_publication_status,
            )

        self.save()

    @staticmethod
    def autocomplete_custom_queryset_filter(search_term):
        return IssueProc.objects.filter(
            Q(journal_proc__acron__icontains=search_term)
            | Q(issue_folder__icontains=search_term)
        )

    def autocomplete_label(self):
        return f"{self.journal_proc} {self.issue_folder}"

    @property
    def status(self):
        return dict(
            migration_status=self.migration_status,
            docs_status=self.docs_status,
            files_status=self.files_status,
            qa_ws_status=self.qa_ws_status,
            public_ws_status=self.public_ws_status,
        )

    class Meta:
        ordering = ["-updated"]
        indexes = [
            models.Index(fields=["issue_folder"]),
            models.Index(fields=["docs_status"]),
            models.Index(fields=["files_status"]),
        ]

    def update(
        self,
        user=None,
        journal_proc=None,
        issue_folder=None,
        issue=None,
        migration_status=None,
        force_update=None,
    ):
        try:
            self.updated_by = user

            self.journal_proc = journal_proc or self.journal_proc
            self.issue_folder = issue_folder or self.issue_folder
            self.issue = issue or self.issue
            self.migration_status = migration_status or self.migration_status
            self.save()
        except Exception as e:
            raise exceptions.IssueProcUpdateError(
                _("Unable to update issue {} {} {} {}").format(
                    journal_proc, issue_folder, type(e), e
                )
            )
        
    @classmethod
    def select_items(
        cls,
        collection_acron_list=None,
        journal_acron_list=None,
        journal_proc_id_list=None,
        publication_year=None,
        issue_folder=None,
        article_status_list=None,
        issue_status_list=None,
        force_update=False,
        force_migrate_document_records=False,
        force_migrate_document_files=False,
        collection_acron=None,
        journal_acron=None,
        issue_proc_id=None,
    ):  
        collection_acron_list = collection_acron_list or []
        if collection_acron:
            collection_acron_list.append(collection_acron)
        journal_acron_list = journal_acron_list or []
        if journal_acron:
            journal_acron_list.append(journal_acron)
        journal_proc_id_list = journal_proc_id_list or []
        params = {}
        if collection_acron_list:
            params["journal_proc__collection__acron__in"] = collection_acron_list
        if journal_acron_list:
            params["journal_proc__acron__in"] = journal_acron_list
        if journal_proc_id_list:
            params["journal_proc__id__in"] = journal_proc_id_list
        if issue_folder:
            params["issue_folder"] = issue_folder
        if publication_year:
            params["issue__publication_year"] = publication_year
        if issue_proc_id:
            params["issue_proc_id"] = issue_proc_id

        selected = cls.objects.filter(**params)
        if force_update:
            selected.exclude(migration_status__in=tracker_choices.PROGRESS_STATUS_REGULAR_TODO).update(migration_status=tracker_choices.PROGRESS_STATUS_REPROC)

        if force_migrate_document_records:
            selected.exclude(docs_status__in=tracker_choices.PROGRESS_STATUS_REGULAR_TODO).update(docs_status=tracker_choices.PROGRESS_STATUS_REPROC)

        if force_migrate_document_files:
            selected.exclude(files_status__in=tracker_choices.PROGRESS_STATUS_REGULAR_TODO).update(files_status=tracker_choices.PROGRESS_STATUS_REPROC)

        q = Q()
        if article_status_list:
            q |= Q(docs_status__in=article_status_list) | Q(files_status__in=article_status_list)
        if issue_status_list:
            q |= Q(migration_status__in=issue_status_list) | Q(qa_ws_status__in=issue_status_list) | Q(public_ws_status__in=issue_status_list)
        return selected.filter(q)

    @classmethod
    def filter_by_status(cls, STATUS):
        return (
            Q(migration_status__in=STATUS)
            | Q(qa_ws_status__in=STATUS)
            | Q(public_ws_status__in=STATUS)
            | Q(docs_status__in=STATUS)
            | Q(files_status__in=STATUS)
        )

    @classmethod
    def items_to_process_info(cls, items):
        return items.values(
            "migration_status",
            "docs_status",
            "files_status",
            "qa_ws_status",
            "public_ws_status",
        ).annotate(total=Count("id"))

    @classmethod
    def files_to_migrate(
        cls, collection, journal_acron, publication_year=None, force_update=None
    ):
        """
        Obtém fascículos com arquivos a migrar.
        
        Filtra fascículos que precisam migrar seus arquivos, alterando
        o status de REPROC para TODO. Se force_update=True, também
        inclui fascículos com status DONE.
        
        Parameters
        ----------
        collection : Collection
            Coleção a processar.
        journal_acron : str
            Acrônimo do periódico.
        publication_year : int, optional
            Ano de publicação para filtrar.
        force_update : bool, optional
            Se True, inclui itens já migrados.
            
        Returns
        -------
        QuerySet
            Fascículos prontos para migração de arquivos.
        """
        q = Q(files_status=tracker_choices.PROGRESS_STATUS_REPROC)
        if force_update:
            q |= (
                Q(files_status=tracker_choices.PROGRESS_STATUS_DONE)
                | Q(files_status=tracker_choices.PROGRESS_STATUS_PENDING)
                | Q(files_status=tracker_choices.PROGRESS_STATUS_BLOCKED)
            )

        cls.objects.filter(
            q,
            collection=collection,
            migration_status=tracker_choices.PROGRESS_STATUS_DONE,
        ).update(files_status=tracker_choices.PROGRESS_STATUS_TODO)

        params = {}
        if publication_year:
            params["issue__publication_year"] = publication_year
        if journal_acron:
            params["journal_proc__acron"] = journal_acron

        return cls.objects.filter(
            files_status=tracker_choices.PROGRESS_STATUS_TODO,
            collection=collection,
            migration_status=tracker_choices.PROGRESS_STATUS_DONE,
            **params,
        )

    def migrate_document_files(
        self, user, force_update, migrate_issue_files_function
    ):
        """
        Migra os arquivos associados ao fascículo.

        Processa e migra todos os arquivos (imagens, PDFs, etc) associados
        ao fascículo, organizando-os no repositório de destino.

        Parameters
        ----------
        user : User
            Usuário que executa a migração.
        force_update : bool
            Se True, reprocessa todos os arquivos.
        migrate_issue_files_function : callable
            Função que realiza a migração dos arquivos.

        Returns
        -------
        dict
            Resultado da migração, no formato:
            {
                "completed": bool,
                "message": str,
                "migrated": int,
                "failures": list,
                "status": str,
                "exception": str or None,
            }
        """
        failures = []
        exception = None

        try:
            if self.files_status == tracker_choices.PROGRESS_STATUS_DONE and not force_update:
                return {
                    "completed": True,
                    "message": "Files already migrated",
                    "migrated": self.issue_files.count(),
                    "failures": failures,
                    "status": self.files_status,
                    "exception": exception,
                }

            self.files_status = tracker_choices.PROGRESS_STATUS_DOING
            self.save()

            migration_result = migrate_issue_files_function(
                user,
                collection=self.collection,
                journal_acron=self.journal_proc.acron,
                issue_folder=self.issue_folder,
                force_update=force_update,
            )
            failures = migration_result.get("exceptions", [])
            migrated = migration_result.get("migrated") or []
            self.issue_files.clear()
            self.issue_files.set(migration_result.get("migrated", []))

            if migrated and failures:
                self.files_status = tracker_choices.PROGRESS_STATUS_PENDING
            elif migrated:
                self.files_status = tracker_choices.PROGRESS_STATUS_DONE
            else:
                self.files_status = tracker_choices.PROGRESS_STATUS_BLOCKED
            self.save()

            return {
                "operation": "migrate_document_files",
                "completed": self.files_status == tracker_choices.PROGRESS_STATUS_DONE,
                "message": "Files",
                "migrated": self.issue_files.count(),
                "failures": failures,
                "status": self.files_status,
                "exception": exception,
            }

        except Exception as e:
            logging.exception(f"Exception: migrate_document_files: {e}")
            exception = traceback.format_exc()
            self.files_status = tracker_choices.PROGRESS_STATUS_BLOCKED
            self.save()

            return {
                "operation": "migrate_document_files",
                "completed": False,
                "message": "Files",
                "migrated": self.issue_files.count(),
                "failures": failures,
                "status": self.files_status,
                "exception": exception,
            }

    @classmethod
    def docs_to_migrate(cls, collection, journal_acron, publication_year, force_update):
        """
        Obtém fascículos com documentos (artigos) a migrar.
        
        Filtra fascículos que precisam migrar seus registros de documentos,
        alterando o status de REPROC para TODO. Se force_update=True, também
        inclui fascículos com status DONE.
        
        Parameters
        ----------
        collection : Collection
            Coleção a processar.
        journal_acron : str
            Acrônimo do periódico.
        publication_year : int
            Ano de publicação para filtrar.
        force_update : bool
            Se True, inclui itens já migrados.
            
        Returns
        -------
        QuerySet
            Fascículos prontos para migração de documentos.
        """
        q = Q(docs_status=tracker_choices.PROGRESS_STATUS_REPROC)
        if force_update:
            q |= (
                Q(docs_status=tracker_choices.PROGRESS_STATUS_DONE)
                | Q(docs_status=tracker_choices.PROGRESS_STATUS_PENDING)
                | Q(docs_status=tracker_choices.PROGRESS_STATUS_BLOCKED)
            )

        cls.objects.filter(
            q,
            collection=collection,
            migration_status=tracker_choices.PROGRESS_STATUS_DONE,
        ).update(docs_status=tracker_choices.PROGRESS_STATUS_TODO)

        params = {}
        if publication_year:
            params["issue__publication_year"] = publication_year
        if journal_acron:
            params["journal_proc__acron"] = journal_acron

        return cls.objects.filter(
            docs_status=tracker_choices.PROGRESS_STATUS_TODO,
            collection=collection,
            migration_status=tracker_choices.PROGRESS_STATUS_DONE,
            **params,
        )
    
    def find_asset(self, basename, name=None):
        if not name:
            name, ext = os.path.splitext(basename)
        # procura a "imagem" no contexto do "issue"
        items = self.issue_files.filter(
            Q(original_name=basename) | Q(original_name__startswith=name + ".")
        )
        if items.exists():
            return items
        # procura a "imagem" no contexto do "journal"
        return MigratedFile.find(
            collection=self.collection,
            journal_acron=self.journal_proc.acron,
            name=name,  
        )

    @classmethod
    def get_id_and_pid_list_to_process(cls, journal_proc, issue_folder, publication_year, issue_pids, status, events):
        events.append("Identify filter: status")
        q = Q(docs_status__in=status) | Q(files_status__in=status)

        events.append("Identify filter: issue_folder / publication_year")
        issue_filter = {}
        if issue_folder:
            issue_filter["issue_folder"] = issue_folder
        if publication_year:
            issue_filter["issue__publication_year"] = publication_year
        
        events.append("Select journal issues to process")
        if issue_filter:
            if issue_pids:
                issue_filter["pid__in"] = issue_pids
            return cls.objects.filter(
                journal_proc=journal_proc,
                **issue_filter
            ).values_list("id", "pid")

        if issue_pids:
            q |= Q(pid__in=issue_pids)

        return cls.objects.filter(
            q,
            journal_proc=journal_proc,
        ).values_list("id", "pid")
    
    def migrate_document_records(self, user, force_update=None, status=None):
        """
        Migra os registros de documentos (artigos) do fascículo.

        Processa os registros de documentos do arquivo acron.id, criando
        ou atualizando ArticleProc para cada artigo.

        Registros processados (todos, se ``force_update``):

        - com novidades (``todo=True``)
        - sem ArticleProc no fascículo (ex.: falha anterior ou excluído por
          ``task_fix_issue_articles``)
        - cujo ArticleProc tem ``migration_status`` em ``status``, exceto
          TODO/REPROC (retomada pedida pelo usuário com qualquer status;
          ex.: BLOCKED por falha em ``register_classic_website_data``).
          TODO/REPROC sem novidades já foram registrados e não são relidos:
          relê-los resetaria as fases já concluídas

        Parameters
        ----------
        user : User
            Usuário que executa a migração.
        force_update : bool, optional
            Se True, reprocessa todos os registros.
        status : list, optional
            Status pedidos na execução; exceto TODO/REPROC, relêem os
            registros dos ArticleProc com esse ``migration_status``.

        Returns
        -------
        dict
            Resultado da migração, no formato:
            {
                "input": {...},
                "output": {...},
                "status": str,
                "completed": bool,
                "exception": str or None,
                "total": int,
                "reset_article_proc_ids": list,
            }

            ``reset_article_proc_ids``: ArticleProc cujo processo foi
            resetado nesta execução (``migration_status`` TODO/REPROC após o
            registro), a migrar mesmo que ``status`` não inclua TODO/REPROC.
        """
        total = 0
        total_id_file_records = 0
        reset_article_proc_ids = []
        exception = None
        output_data = {}
        input_data = {}
        new_status = self.docs_status

        try:
            if not self.journal_proc:
                raise ValueError(f"IssueProc ({self}) has no journal_proc")

            id_file_records = IdFileRecord.document_records_to_migrate(
                collection=self.collection,
                issue_pid=self.pid,
            )
            total_id_file_records = id_file_records.count()
            input_data["total_id_file_records"] = total_id_file_records
            input_data["total_id_file_records_to_migrate"] = total_id_file_records

            article_procs = ArticleProc.objects.filter(
                issue_proc=self,
            )
            total_articleprocs = article_procs.count()

            input_data["total_articleprocs"] = total_articleprocs
            input_data["force_update"] = force_update
            input_data["docs_status"] = self.docs_status

            force_update = (
                force_update or
                not total_articleprocs or
                self.docs_status in tracker_choices.PROGRESS_STATUS_REGULAR_TODO
            )

            if not force_update:
                registered_pids = article_procs.values("pid")
                to_do = Q(todo=True) | ~Q(item_pid__in=registered_pids)
                status_to_reread = [
                    item for item in (status or [])
                    if item not in tracker_choices.PROGRESS_STATUS_REGULAR_TODO
                ]
                if status_to_reread:
                    pids_to_reread = article_procs.filter(
                        migration_status__in=status_to_reread
                    ).values("pid")
                    to_do |= Q(item_pid__in=pids_to_reread)
                id_file_records = id_file_records.filter(to_do)
            input_data["total_id_file_records_to_migrate"] = id_file_records.count()

            journal_data = self.journal_proc.get_migrated_data(user)
            issue_data = self.get_migrated_data(user)
            exceptions = {}
            processed_record_ids = []
            # registros alterados durante o processamento continuam todo=True
            started_at = timezone.now()
            for record in id_file_records:
                try:
                    data = record.get_record_data(
                        journal_data,
                        issue_data,
                    )
                    article_proc = ArticleProc.create_or_update(
                        issue_proc=self,
                        user=user,
                        pid=record.item_pid,
                        data=data["data"],
                        force_update=force_update,
                    )
                    if not article_proc:
                        raise ValueError(f"Unable to create ArticleProc for PID {record.item_pid}")
                    total += 1
                    processed_record_ids.append(record.id)
                    if (
                        article_proc.migration_status
                        in tracker_choices.PROGRESS_STATUS_REGULAR_TODO
                    ):
                        reset_article_proc_ids.append(article_proc.id)
                except Exception:
                    exceptions[record.item_pid] = traceback.format_exc()

            output_data["exceptions"] = exceptions
            output_data["total_failed"] = len(exceptions)
            output_data["total_done"] = (
                input_data["total_id_file_records_to_migrate"] - output_data["total_failed"]
            )
            output_data["total_migrated"] = total
            output_data["total_reset"] = len(reset_article_proc_ids)
            IdFileRecord.objects.filter(
                id__in=processed_record_ids, updated__lte=started_at
            ).update(todo=False)

            new_status = self.get_new_docs_status(total_id_file_records)

        except Exception:
            exception = traceback.format_exc()
            new_status = tracker_choices.PROGRESS_STATUS_BLOCKED

        if new_status != self.docs_status:
            self.docs_status = new_status
            self.save()

        return {
            "input": input_data,
            "output": output_data,
            "status": self.docs_status,
            "completed": self.docs_status == tracker_choices.PROGRESS_STATUS_DONE,
            "exception": exception,
            "total": total,
            "reset_article_proc_ids": reset_article_proc_ids,
        }

    def get_new_docs_status(self, total_id_file_records=None):
        if total_id_file_records is None:
            total_id_file_records = IdFileRecord.document_records_to_migrate(
                collection=self.collection,
                issue_pid=self.pid,
            ).count()
        total_articleprocs = ArticleProc.objects.filter(
            issue_proc=self,
        ).count()
        if total_id_file_records == 0:
            return tracker_choices.PROGRESS_STATUS_BLOCKED
        if total_articleprocs == 0:
            return tracker_choices.PROGRESS_STATUS_TODO
        if total_articleprocs == total_id_file_records:
            return tracker_choices.PROGRESS_STATUS_DONE
        return tracker_choices.PROGRESS_STATUS_PENDING

    @staticmethod
    def with_issue_pid(issue):
        """IssueProc do fascículo com PID preenchido (nem nulo, nem vazio)."""
        return IssueProc.objects.filter(issue=issue, pid__isnull=False).exclude(pid="")

    @staticmethod
    def has_issue_pid(issue):
        """True se o fascículo tem IssueProc com PID preenchido."""
        return IssueProc.with_issue_pid(issue).exists()

    @staticmethod
    def get_issue_pid(issue, collection=None):
        """
        PID do fascículo (obtido do core e registrado em IssueProc).

        Sem ``collection``, o PID tem que ser o mesmo em todas as coleções
        do fascículo; não é escolhido um IssueProc qualquer.

        Returns:
            PID do fascículo ou None, se não há IssueProc

        Raises:
            IssuePidMismatchError: PIDs diferentes entre os IssueProc
        """
        items = IssueProc.with_issue_pid(issue)
        if collection:
            items = items.filter(collection=collection)
        pids = {}
        for acron, pid in items.values_list("collection__acron", "pid"):
            pids.setdefault(pid, []).append(acron)
        if not pids:
            return None
        if len(pids) > 1:
            raise exceptions.IssuePidMismatchError(
                issue,
                missing_collections=[],
                conflicts=[],
                multiple=[
                    {"core_pid": None, "local_pid": pid, "collections": acrons}
                    for pid, acrons in pids.items()
                ],
            )
        return list(pids)[0]

    @property
    def bundle_id(self):
        if not self.journal_proc or not self.journal_proc.pid:
            return ""
        if not self.issue or not self.issue.bundle_id_suffix:
            return ""
        return "-".join([self.journal_proc.pid, self.issue.bundle_id_suffix])

    @classmethod
    def get_total_status(cls, journal_proc_id, item_type, issue_proc_id=None):
        params = {}
        if issue_proc_id:
            params["id"] = issue_proc_id
        if item_type == "article":
            items = []
            for item in cls.objects.filter(journal_proc_id=journal_proc_id, **params).values(
                "docs_status",
                "files_status",
            ).annotate(
                total=Count("id"),
            ).order_by("-total"):
                total = item.pop("total")
                items.append({"total": total, "status": item})
            return items
            
        items = []
        for item in cls.objects.filter(journal_proc_id=journal_proc_id, **params).values(
            "migration_status",
            "qa_ws_status",
            "public_ws_status"
        ).annotate(
            total=Count("id"),
        ).order_by("-total"):
            total = item.pop("total")
            items.append({"total": total, "status": item})
        return items


class ArticleEventCreateError(Exception): ...


class ArticleEventReportCreateError(Exception): ...


def proc_directory_path(instance, filename):
    name, ext = os.path.splitext(filename)
    return os.path.join("proc", *name.split("-"), filename)


class ArticleProc(BaseProc, ClusterableModel):
    """
    Registra e coordena o fluxo de migração e publicação de um artigo.

    Responsabilidades diretas
    -------------------------
    - Extração de XML (nativo ou convertido de HTML) via ``get_xml``.
    - Geração do pacote SPS e registro no PID Provider via
      ``generate_sps_package``.
    - Sincronização com o CORE via ``synchronize``.
    - Verificação de presença e integridade no site clássico via
      ``check_classic_website_content`` / ``check_classic_page_url_and_content``,
      atualizando ``pid_status``.
    - Orquestração do fluxo completo em ``migrate_article``.

    Responsabilidades delegadas
    ---------------------------
    Publicação nos sites QA/PUBLIC e verificação de disponibilidade das
    páginas públicas são gerenciadas por ``ArticleCollection``
    (``article.models``).  ``ArticleProc`` expõe a property
    ``article_collection`` apenas como ponto de acesso conveniente.

    Campos de status
    ----------------
    xml_status : str
        Progresso da extração/conversão do XML.
    sps_pkg_status : str
        Progresso da geração e registro do pacote SPS.
    pid_status : str
        Resultado da verificação no site clássico (``migration.choices``).
    migration_status / qa_ws_status / public_ws_status : str
        Herdados de ``BaseProc``; controlam o pipeline de migração e
        publicação nos websites.
    """

    migrated_data = models.ForeignKey(
        MigratedArticle, on_delete=models.SET_NULL, null=True, blank=True
    )
    issue_proc = models.ForeignKey(
        IssueProc, on_delete=models.SET_NULL, null=True, blank=True
    )
    pkg_name = models.CharField(
        _("Package name"), max_length=100, null=True, blank=True
    )
    main_lang = models.CharField(
        _("Main lang"), max_length=2, blank=True, null=True
    )
    sps_pkg = models.ForeignKey(
        SPSPkg, on_delete=models.SET_NULL, null=True, blank=True
    )
    xml_status = models.CharField(
        _("XML status"),
        max_length=8,
        choices=tracker_choices.PROGRESS_STATUS,
        default=tracker_choices.PROGRESS_STATUS_TODO,
        blank=True,
        null=True,
    )
    sps_pkg_status = models.CharField(
        _("SPS Pkg status"),
        max_length=8,
        choices=tracker_choices.PROGRESS_STATUS,
        default=tracker_choices.PROGRESS_STATUS_TODO,
        blank=True,
        null=True,
    )
    pid_status = models.CharField(
        _("PID Status"),
        max_length=14,
        choices=migration_choices.PID_STATUS,
        default=migration_choices.PID_STATUS_UNKNOWN,
        blank=True,
        null=True,
    )
    processed_xml = models.FileField(
        _("Processed XML"),
        upload_to=proc_directory_path,
        null=True,
        blank=True,
        help_text=_("Native XML + modifications or converted XML from HTML"),
        max_length=300,
    )

    base_form_class = ProcAdminModelForm
    ProcResult = ArticleProcResult

    panel_files = [
        FieldPanel("pkg_name", read_only=True),
        FieldPanel("processed_xml"),
        AutocompletePanel("sps_pkg", read_only=True),
    ]
    panel_status = [
        FieldPanel("pid_status", read_only=True),
        FieldPanel("xml_status"),
        FieldPanel("sps_pkg_status"),
        FieldPanel("migration_status"),
        FieldPanel("qa_ws_status"),
        FieldPanel("public_ws_status"),
    ]
    panel_proc_result = [
        InlinePanel("article_proc_result", label=_("Event newest to oldest")),
    ]
    edit_handler = TabbedInterface(
        [
            ObjectList(panel_status, heading=_("Status")),
            ObjectList(panel_files, heading=_("Files")),
            ObjectList(panel_proc_result, heading=_("Events")),
        ]
    )

    MigratedDataClass = MigratedArticle

    class Meta:
        ordering = ["-updated"]
        indexes = [
            models.Index(fields=["pkg_name"]),
            models.Index(fields=["pid_status"]),
            models.Index(fields=["xml_status"]),
            models.Index(fields=["sps_pkg_status"]),
        ]

    # ── static / class ──

    @staticmethod
    def get_pid_status_total(collection):
        data = {"collection": collection.acron}
        for item in ArticleProc.objects.filter(collection=collection).values(
            "pid_status"
        ).annotate(total=Count("pid")):
            data[item["pid_status"]] = item["total"]
        return data

    @classmethod
    def create_or_update(cls, issue_proc, user, pid, data, force_update):
        article_proc = cls.register_classic_website_data(
            user=user,
            collection=issue_proc.collection,
            pid=pid,
            data=data,
            content_type="article",
            force_update=force_update,
        )
        if not article_proc:
            raise cls.DoesNotExist(
                f"Unable to create ArticleProc for {pid}"
            )

        pkg_name = None
        main_lang = None
        migrated_article = article_proc.migrated_data

        if migrated_article:
            document = migrated_article.document
            pkg_name = document.filename_without_extension
            main_lang = document.original_language

            if not migrated_article.file_type:
                migrated_article.file_type = document.file_type
                migrated_article.save()

        # mantém o migration_status definido por register_classic_website_data
        # (TODO/REPROC, se há dados novos ou alterados; ou PENDING, IGNORED,
        # BLOCKED, DONE, que não devem voltar a TODO)
        article_proc.update(
            issue_proc=issue_proc,
            pkg_name=pkg_name,
            user=user,
            main_lang=main_lang,
            force_update=force_update,
        )
        return article_proc

    @classmethod
    def mark_for_reprocessing(
        cls, issue_proc, article_pids=None, article_proc_ids=None
    ):
        params = {"issue_proc": issue_proc}
        if article_pids:
            params["pid__in"] = article_pids
        if article_proc_ids:
            params["id__in"] = article_proc_ids
        cls.objects.filter(**params).update(
            xml_status=tracker_choices.PROGRESS_STATUS_REPROC,
            sps_pkg_status=tracker_choices.PROGRESS_STATUS_REPROC,
            migration_status=tracker_choices.PROGRESS_STATUS_REPROC,
        )

    @classmethod
    def delete_queryset(cls, qs):
        ArticleProcResult.objects.filter(proc__in=qs).delete()
        qs.delete()

    # ── status propagation ──

    def propagate_reproc_or_todo_status(self):
        if self.xml_status == tracker_choices.PROGRESS_STATUS_REPROC:
            self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_REPROC
        if self.sps_pkg_status == tracker_choices.PROGRESS_STATUS_REPROC:
            self.migration_status = tracker_choices.PROGRESS_STATUS_REPROC
        if self.migration_status == tracker_choices.PROGRESS_STATUS_REPROC:
            self.set_qa_ws_status(tracker_choices.PROGRESS_STATUS_REPROC)
        if self.qa_ws_status == tracker_choices.PROGRESS_STATUS_REPROC:
            self.set_public_ws_status(tracker_choices.PROGRESS_STATUS_REPROC)
        self.save()

    # ── identification ──

    @property
    def identification(self):
        if self.sps_pkg:
            return self.sps_pkg.sps_pkg_name
        if self.issue_proc:
            return f"{self.issue_proc} {self.pkg_name}"
        return f"{self.pid} {self.collection}"

    def __str__(self):
        return self.identification

    def autocomplete_label(self):
        return self.identification

    # ── update ──

    def update(
        self,
        issue_proc=None,
        pkg_name=None,
        migration_status=None,
        user=None,
        main_lang=None,
        force_update=None,
    ):
        try:
            self.updated_by = user
            self.issue_proc = issue_proc
            self.pkg_name = pkg_name
            self.main_lang = main_lang
            self.migration_status = migration_status or self.migration_status
            if not self.migrated_data or not self.migrated_data.data:
                self.pid_status = migration_choices.PID_STATUS_MISSING
            if self.migration_status in tracker_choices.PROGRESS_STATUS_REGULAR_TODO:
                # a migrar: as etapas seguintes (xml, pacote, publicação)
                # serão refeitas
                self.xml_status = tracker_choices.PROGRESS_STATUS_TODO
                self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_TODO
                self.set_qa_ws_status(tracker_choices.PROGRESS_STATUS_TODO)
                self.set_public_ws_status(tracker_choices.PROGRESS_STATUS_TODO)
            self.save()
        except Exception as e:
            raise exceptions.ArticleProcUpdateError(
                _("Unable to update article_proc{} {} {} {}").format(
                    issue_proc, pkg_name, type(e), e
                )
            )

    # ── XML extraction ──

    def get_xml(self, user):
        try:
            detail = {}
            operation = self.start(user, "get xml")
            self.xml_status = tracker_choices.PROGRESS_STATUS_DOING
            self.save()
            try:
                delete_files(self.processed_xml.file.path)
            except Exception:
                pass

            migrated_data = self.migrated_data
            document = migrated_data.document
            migrated_document_publication_day = (
                document.get_complete_article_publication_date()
            )

            if not migrated_data.file_type:
                migrated_data.file_type = document.file_type
                migrated_data.save()

            detail["file_type"] = migrated_data.file_type
            if detail["file_type"] == "html":
                xml_file_path = self.get_xml_from_html(user, detail)
                xml_with_pre = list(
                    XMLWithPre.create(path=xml_file_path)
                )[0]
            else:
                xml_with_pre = self.get_xml_from_native(detail)
                xml_file_path = None

            self.save_processed_xml(
                xml_with_pre, detail,
                migrated_document_publication_day,
            )
            self.xml_status = tracker_choices.PROGRESS_STATUS_DONE
            self.save()

            completed = self.xml_status == tracker_choices.PROGRESS_STATUS_DONE
            operation.finish(user, completed=completed, detail=detail)
            return completed
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            self.xml_status = tracker_choices.PROGRESS_STATUS_BLOCKED
            self.save()
            operation.finish(
                user, exc_traceback=exc_traceback, exception=e
            )
            return self.xml_status == tracker_choices.PROGRESS_STATUS_TODO

    def get_xml_from_native(self, detail):
        try:
            xml_with_pre = list(
                XMLWithPre.create(path=self.migrated_xml.file.path)
            )[0]
        except IndexError as e:
            raise XMLVersionXmlWithPreError(
                _("Unable to get xml_with_pre from native for {}: {}").format(
                    self, e
                )
            )
        try:
            detail["fix_inline_graphic_in_caption"] = (
                fix_inline_graphic_in_caption(xml_with_pre.xmltree)
            )
        except Exception as e:
            logging.exception(e)
            raise
        try:
            article_publication_date = xml_with_pre.article_publication_date
            if (
                not article_publication_date
                or len(article_publication_date) != 10
            ):
                processing_date = self.migrated_data.document.processing_date
                if processing_date:
                    article_publication_date = datetime.strptime(
                        processing_date, "%Y%m%d"
                    ).strftime("%Y-%m-%d")
                else:
                    article_publication_date = (
                        xml_with_pre.get_complete_publication_date()
                    )
                xml_with_pre.article_publication_date = article_publication_date
        except Exception as e:
            logging.exception(e)
            raise
        return xml_with_pre

    def get_xml_from_html(self, user, detail):
        migrated_data = self.migrated_data
        classic_ws_doc = migrated_data.document
        htmlxml = HTMLXML.create_or_update(
            user=user,
            migrated_article=migrated_data,
            n_references=len(classic_ws_doc.citations or []),
            record_types="|".join(classic_ws_doc.record_types or []),
        )
        detail["html_to_xml"] = htmlxml.html_to_xml(user, self)
        self.xml_status = htmlxml.html2xml_status
        if os.path.isfile(htmlxml.file.path):
            return htmlxml.file.path

    @property
    def xml_with_pre(self):
        try:
            return list(XMLWithPre.create(path=self.processed_xml.path))[0]
        except Exception as e:
            raise XMLVersionXmlWithPreError(
                _("Unable to get xml_with_pre for {}: {}").format(self, e)
            )

    def free_processed_xml_path(self, filename):
        """
        Remove o arquivo que ocupa o caminho de destino de processed_xml
        quando nenhum outro ArticleProc o referencia (arquivo órfão ou do
        próprio ArticleProc).

        Sem isso, o storage acrescentaria um sufixo aleatório ao nome
        (ex.: 0034-8910-rsp-38-02-24_Ba7KXdi.xml), e o nome do arquivo é
        o nome do pacote nas leituras seguintes.
        Arquivo de outro ArticleProc é mantido.
        """
        field = self.processed_xml.field
        target = field.generate_filename(self, filename)
        storage = self.processed_xml.storage
        if not storage.exists(target):
            return
        if (
            ArticleProc.objects.filter(processed_xml=target)
            .exclude(pk=self.pk)
            .exists()
        ):
            return
        storage.delete(target)

    def save_processed_xml(
        self, xml_with_pre, detail,
        migrated_document_publication_day,
    ):
        try:
            if not xml_with_pre:
                raise ValueError("ArticleProc.save_processed_xml requires xml_with_pre")

            # se necessario, completa xml_with_pre.v2
            if self.pid and xml_with_pre.v2 != self.pid:
                xml_with_pre.v2 = self.pid

            # se necessario, completa xml_with_pre.order
            order = str(int(self.pid[-5:]))
            if (
                not xml_with_pre.order
                or str(int(xml_with_pre.order)) != order
            ):
                xml_with_pre.order = order

            # se necessario, completa xml_with_pre.article_publication_date
            try:
                article_date = xml_with_pre.article_publication_date
            except Exception:
                article_date = None
            if not article_date:
                xml_with_pre.article_publication_date = (
                    migrated_document_publication_day
                    or xml_with_pre.get_complete_publication_date()
                )

            # identifica a coleção de origem do XML (custom-meta)
            collection_acron = self.collection.acron
            if collection_acron != xml_with_pre.collection:
                xml_with_pre.collection = collection_acron

            # o acrônimo do periódico depende da coleção (JournalProc.acron);
            # o do XML / registro title pode ser o de outra coleção
            journal_acron = self.journal_proc.acron
            if journal_acron and journal_acron != xml_with_pre.journal_acron:
                xml_with_pre.journal_acron = journal_acron

            # se o artigo já tem pid v3, mantém no XML processado
            # (o pid v3 só era inserido no XML do pacote sps)
            pid_v3 = self.sps_pkg and self.sps_pkg.pid_v3
            if pid_v3 and xml_with_pre.v3 != pid_v3:
                xml_with_pre.v3 = pid_v3

            # padroniza o nome do pacote
            # (xml_with_pre.sps_pkg_name prioriza o nome do arquivo de origem,
            # que não reflete o acrônimo do periódico na coleção)
            sps_pkg_name = xml_with_pre.build_sps_pkg_name()
            xml_with_pre.built_sps_pkg_name = sps_pkg_name

            # atualiza detalhe da operação
            detail.update(xml_with_pre.data)
            detail["sps_pkg_name"] = sps_pkg_name

            try:
                # apagar arquivo atual para poupar espaço
                os.unlink(self.processed_xml.path)
            except Exception:
                pass

            # o nome do arquivo será o sps_pkg_name das próximas leituras
            # de self.xml_with_pre (provided_sps_pkg_name)
            self.free_processed_xml_path(sps_pkg_name + ".xml")
            self.processed_xml.save(
                sps_pkg_name + ".xml",
                ContentFile(xml_with_pre.tostring()),
                save=False,
            )
        except Exception as e:
            raise ArticleProcSaveProcessedXMLError(
                _(
                    "Unable to save processed xml from {}: {}"
                ).format(self.pkg_name, traceback.format_exc())
            )

    @classmethod
    def select_items(
        cls,
        issue_proc_id=None,
        collection_acron_list=None,
        journal_acron_list=None,
        issue_folder=None,
        publication_year=None,
        status_list=None,
        include_id_list=None,
    ):
        """
        ``include_id_list``: ids selecionados também, independentemente de
        ``status_list`` (ex.: ArticleProc resetados nesta execução).
        """
        params = {}
        if publication_year:
            params["issue_proc__issue__publication_year"] = publication_year
        if issue_folder:
            params["issue_proc__issue_folder"] = issue_folder
        if collection_acron_list:
            params["collection__acron__in"] = collection_acron_list
        if journal_acron_list:
            params["issue_proc__journal_proc__acron__in"] = journal_acron_list
        if issue_proc_id:
            params["issue_proc_id"] = issue_proc_id

        qs_status = Q()
        if status_list:
            qs_status = (
                Q(migration_status__in=status_list)
                | Q(xml_status__in=status_list)
                | Q(sps_pkg_status__in=status_list)
                | Q(qa_ws_status__in=status_list)
                | Q(public_ws_status__in=status_list)
            )
            if include_id_list:
                qs_status |= Q(id__in=include_id_list)
        return cls.objects.filter(
            qs_status,
            **params,
        )

    @property
    def current_migration_step_status(self):
        """
        Status da primeira fase da migração não concluída (DONE), na ordem
        em que são executadas por ``migrate_article``: xml_status,
        sps_pkg_status, migration_status. None se todas estão concluídas.

        É o ponto de onde a migração é retomada.
        """
        for step_status in (
            self.xml_status,
            self.sps_pkg_status,
            self.migration_status,
        ):
            if step_status != tracker_choices.PROGRESS_STATUS_DONE:
                return step_status
        return None

    @property
    def migration_progress_status(self):
        """
        Status do andamento da migração do artigo, usado para decidir se
        ele é migrado com os status pedidos (``needs_migration``):

        - ``migration_status`` IGNORED, PENDING ou BLOCKED: aguarda ação do
          usuário
        - senão, o status da fase de onde a migração é retomada
          (``current_migration_step_status``)
        - DONE, se todas as fases estão concluídas
        """
        waiting_for_user = self.migration_status in (
            tracker_choices.PROGRESS_STATUS_IGNORED,
            tracker_choices.PROGRESS_STATUS_PENDING,
            tracker_choices.PROGRESS_STATUS_BLOCKED,
        )
        if waiting_for_user:
            return self.migration_status
        return (
            self.current_migration_step_status
            or tracker_choices.PROGRESS_STATUS_DONE
        )

    def needs_migration(self, status):
        """
        Indica se o artigo deve ser migrado (``migrate_article``): se
        ``migration_progress_status`` estiver em ``status`` (qualquer
        status aceito pela tarefa).

        - rotina (TODO/REPROC): fases a fazer ou a reprocessar; uma fase que
          falhou (BLOCKED) não é retomada
        - status explícito (ex.: BLOCKED, PENDING, DOING): retoma da fase
          com esse status
        - DONE: refaz todas as fases dos artigos já migrados

        Artigos já migrados (DONE) com somente ``qa_ws_status`` ou
        ``public_ws_status`` em ``status`` não são migrados novamente;
        apenas publicados.
        """
        return self.migration_progress_status in status

    @classmethod
    def select_items_to_publish(
        cls, articles, website_kind, status, migrated_ids=None
    ):
        """
        Ids dos artigos de ``articles`` a publicar no website
        ``website_kind`` (QA ou PUBLIC).

        - somente migrados (DONE) e com pid v3 registrado
        - com ``qa_ws_status``/``public_ws_status`` em ``status``; os
          migrados nesta execução (``migrated_ids``), também os pendentes
          (ver ``get_status_to_publish``)
        - no PUBLIC, somente os já publicados no QA (DONE) ou cujo QA não é
          usado (IGNORED); por isso, publicar primeiro no QA
        """
        field = (
            "qa_ws_status" if website_kind == collection_choices.QA
            else "public_ws_status"
        )
        query = Q(**{f"{field}__in": status})
        if migrated_ids:
            query |= Q(
                id__in=migrated_ids,
                **{f"{field}__in": cls.get_status_to_publish(status, migrated=True)},
            )
        items = articles.filter(
            query,
            migration_status=tracker_choices.PROGRESS_STATUS_DONE,
            sps_pkg__collection_pid_v2__pid_provider_xml__v3__isnull=False,
        )
        if website_kind == collection_choices.PUBLIC:
            items = items.filter(
                qa_ws_status__in=(
                    tracker_choices.PROGRESS_STATUS_DONE,
                    tracker_choices.PROGRESS_STATUS_IGNORED,
                )
            )
        return list(items.values_list("id", flat=True))

    @classmethod
    def get_journal_and_issue_proc_ids(
        cls,
        collection_acron_list=None,
        journal_acron_list=None,
        issue_folder=None,
        publication_year=None,
        status_list=None,
        force_migrate_document_records=None,
        force_migrate_document_files=None,
    ):
        """
        Retorna os IDs de JournalProc e IssueProc agrupados por periódico.

        Realiza a busca combinada em ArticleProc e IssueProc aplicando os
        filtros informados e agrupa os IDs de fascículos (issue_proc_id) em
        um conjunto mapeado pela tupla identificadora do periódico
        (journal_proc_id, journal_acron).

        Returns:
            dict: Dicionário no formato:
                {
                    (journal_proc_id, journal_acron): {
                        "issue_proc_id_list": {issue_proc_id1, issue_proc_id2, ...},
                        "issue_folder": issue_folder,
                    },
                    ...
                }
        """
        # ArticleProc.issue_proc é anulável: artigos sem fascículo não têm
        # journal_proc_id. Sem o filtro, o agrupamento abaixo incluiria uma
        # chave sem periódico.
        list_from_article = set(
            cls.select_items(
                collection_acron_list=collection_acron_list,
                journal_acron_list=journal_acron_list,
                issue_folder=issue_folder,
                publication_year=publication_year,
                status_list=status_list,
            )
            .filter(issue_proc__journal_proc__isnull=False)
            .values_list(
                "issue_proc__journal_proc_id", "issue_proc__journal_proc__acron", "issue_proc_id"
            )
        )
        # IssueProc.journal_proc é anulável: fascículos sem periódico não têm
        # journal_proc_id e ficam fora do agrupamento.
        list_from_issue = set(
            IssueProc.select_items(
                collection_acron_list=collection_acron_list,
                journal_acron_list=journal_acron_list,
                issue_folder=issue_folder,
                publication_year=publication_year,
                article_status_list=status_list,
                force_migrate_document_records=force_migrate_document_records,
                force_migrate_document_files=force_migrate_document_files,
            )
            .filter(journal_proc__isnull=False)
            .values_list(
                "journal_proc_id", "journal_proc__acron", "id"
            )
        )
        items_to_process = {}
        items = list_from_issue | list_from_article
        for journal_proc_id, journal_acron, issue_proc_id in items:
            items_to_process.setdefault(
                (journal_proc_id, journal_acron),
                {"issue_proc_id_list": set(), "issue_folder": issue_folder},
            )["issue_proc_id_list"].add(issue_proc_id)

        # novidades do site clássico (acron.id alterado ou registros
        # IdFileRecord com todo=True) só são identificadas em
        # task_migrate_and_publish_articles_by_journal; por isso, os
        # periódicos filtrados são incluídos mesmo sem ArticleProc/IssueProc
        # pendente (com conjunto de issue_proc_id vazio).
        # Com issue_folder/publication_year, somente se nada for encontrado,
        # para não ampliar a seleção pedida.
        has_issue_filter = bool(issue_folder or publication_year)
        found_items_with_issue_filter = has_issue_filter and bool(items_to_process)
        if not found_items_with_issue_filter:
            for journal_proc_id, journal_acron in (
                JournalProc.select_items(
                    collection_acron_list=collection_acron_list,
                    journal_acron_list=journal_acron_list,
                    has_issue_proc=True,
                )
                .values_list("id", "acron")
                .distinct()
            ):
                items_to_process.setdefault(
                    (journal_proc_id, journal_acron),
                    {"issue_proc_id_list": set(), "issue_folder": issue_folder},
                )
        return items_to_process

    @classmethod
    def filter_by_status(cls, STATUS):
        return (
            Q(migration_status__in=STATUS)
            | Q(qa_ws_status__in=STATUS)
            | Q(public_ws_status__in=STATUS)
            | Q(xml_status__in=STATUS)
            | Q(sps_pkg_status__in=STATUS)
        )

    @classmethod
    def items_to_process_info(cls, items):
        return items.values(
            "xml_status", "sps_pkg_status", "migration_status",
            "qa_ws_status", "public_ws_status",
        ).annotate(total=Count("id"))

    @classmethod
    def items_to_get_xml(
        cls, collection_acron=None, journal_acron=None,
        publication_year=None, issue_folder=None, force_update=None,
    ):
        params = {}
        params["issue_proc__files_status"] = tracker_choices.PROGRESS_STATUS_DONE
        params["issue_proc__docs_status"] = tracker_choices.PROGRESS_STATUS_DONE
        if collection_acron:
            params["collection__acron"] = collection_acron
        if journal_acron:
            params["issue_proc__journal_proc__acron"] = journal_acron
        if publication_year:
            params["issue_proc__issue__publication_year"] = publication_year
        if issue_folder:
            params["issue_proc__issue_folder"] = issue_folder

        q = Q(xml_status=tracker_choices.PROGRESS_STATUS_REPROC)
        if force_update:
            q |= (
                Q(xml_status=tracker_choices.PROGRESS_STATUS_DONE)
                | Q(xml_status=tracker_choices.PROGRESS_STATUS_PENDING)
                | Q(xml_status=tracker_choices.PROGRESS_STATUS_BLOCKED)
            )
        cls.objects.filter(q, **params).update(
            xml_status=tracker_choices.PROGRESS_STATUS_TODO,
        )
        count = cls.objects.filter(
            xml_status=tracker_choices.PROGRESS_STATUS_TODO, **params,
        ).count()
        logging.info(f"items_to_get_xml: {count} {params}")
        return cls.objects.filter(
            xml_status=tracker_choices.PROGRESS_STATUS_TODO, **params,
        )

    @classmethod
    def items_to_build_sps_pkg(
        cls, collection_acron, journal_acron, publication_year,
        issue_folder, force_update,
    ):
        params = {"xml_status": tracker_choices.PROGRESS_STATUS_DONE}
        if collection_acron:
            params["collection__acron"] = collection_acron
        if journal_acron:
            params["issue_proc__journal_proc__acron"] = journal_acron
        if publication_year:
            params["issue_proc__issue__publication_year"] = publication_year
        if issue_folder:
            params["issue_proc__issue_folder"] = issue_folder

        q = Q(sps_pkg_status=tracker_choices.PROGRESS_STATUS_REPROC)
        if force_update:
            q |= (
                Q(sps_pkg_status=tracker_choices.PROGRESS_STATUS_DONE)
                | Q(sps_pkg_status=tracker_choices.PROGRESS_STATUS_PENDING)
                | Q(sps_pkg_status=tracker_choices.PROGRESS_STATUS_BLOCKED)
            )
        cls.objects.filter(q, **params).update(
            sps_pkg_status=tracker_choices.PROGRESS_STATUS_TODO,
        )
        return cls.objects.filter(
            sps_pkg_status=tracker_choices.PROGRESS_STATUS_TODO, **params,
        )

    @classmethod
    def items_to_check_url_and_content(cls, collection=None, force_update=False):
        exclude_list = [
            migration_choices.PID_STATUS_MISSING,
            migration_choices.PID_STATUS_EXCEEDING,
        ]
        if not force_update:
            exclude_list.append(migration_choices.PID_STATUS_PUBLIC_VALID)

        params = {}
        if collection:
            params["collection"] = collection
        if exclude_list:
            return cls.objects.filter(**params).exclude(
                pid_status__in=exclude_list
            )
        return cls.objects.filter(**params)

    # ── file properties ──

    @property
    def renditions(self):
        return self.issue_proc.issue_files.filter(
            pkg_name=self.pkg_name, component_type="rendition"
        )

    @property
    def migrated_xml(self):
        for item in self.issue_proc.issue_files.filter(
            pkg_name=self.pkg_name, component_type="xml"
        ).iterator():
            if not item.file or not item.file.path:
                continue
            if not os.path.isfile(item.file.path):
                continue
            return item
        filenames = list(self.issue_proc.issue_files.filter(
            pkg_name=self.pkg_name,
        ).values("pkg_name", "component_type", "original_name"))
        raise MigratedFile.DoesNotExist(
            _("No migrated XML file found for {} ({}): {}").format(
                self.pkg_name, self.issue_proc, filenames
            )
        )

    @property
    def translation_files(self):
        return self.issue_proc.issue_files.filter(
            component_type="html", pkg_name=self.pkg_name,
        ).order_by("-updated")

    @property
    def translations(self):
        part = {"1": "before references", "2": "after references"}
        xhtmls = {}
        for item in self.translation_files.iterator():
            if not item.text:
                continue
            lang = item.lang
            if lang in xhtmls:
                continue
            hc = HTMLContent(item.text)
            xhtmls.setdefault(lang, {})
            xhtmls[lang][part[item.part]] = hc.content
        return xhtmls

    # ── SPS package ──

    def generate_sps_package(self, user):
        # o arquivo é apagado depois do registro do pacote (ver
        # proc.processed_xml); para gerar novamente, obtém o XML de novo
        if not has_processed_xml_file(self) and not self.get_xml(user):
            return False
        try:
            operation = self.start(user, "generate_sps_package")
            self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_DOING
            self.save()
            completed = False
            pid_v3 = None
            detail = {}
            with TemporaryDirectory() as output_folder:
                xml_with_pre = self.xml_with_pre
                builder = PkgZipBuilder(xml_with_pre)
                sps_pkg_zip_path = builder.build_sps_package(
                    output_folder,
                    renditions=list(self.renditions),
                    translations=self.translations,
                    main_paragraphs_lang=(
                        self.migrated_data.n_paragraphs and self.main_lang
                    ),
                    issue_proc=self.issue_proc,
                )
                self.sps_pkg = SPSPkg.create_or_update(
                    user, sps_pkg_zip_path,
                    origin=package_choices.PKG_ORIGIN_MIGRATION,
                    is_public=True,
                    original_pkg_components=builder.components,
                    texts=builder.texts,
                    article_proc=self,
                )
                detail["replacements"] = builder.replacements
                if self.sps_pkg:
                    detail.update(self.sps_pkg.data)
                    completed = self.sps_pkg.is_complete
                    pid_v3 = self.sps_pkg.pid_v3
            self.update_sps_pkg_status()
            delete_processed_xml_file(self)
            operation.finish(user, completed=completed, detail=detail)
            return bool(pid_v3)
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_BLOCKED
            self.save()
            operation.finish(
                user, exc_traceback=exc_traceback, exception=e, detail=detail
            )

    def fix_pid_v2(self, user):
        """
        Corrige o pid v2 do documento na coleção, se diferente do pid do
        artigo no site clássico (MigratedArticle.pid da coleção), reprocessando
        o artigo: o XML recebe o pid v2 correto e é registrado novamente,
        atualizando o pid v2 da coleção (CollectionPidV2)
        """
        if not self.sps_pkg or not self.migrated_data or not self.migrated_data.pid:
            return
        if self.migrated_data.collection_id != self.collection_id:
            return
        if self.sps_pkg.get_pid_v2() == self.migrated_data.pid:
            return
        self.migrate_article(user, force_update=True)

    @classmethod
    def mark_to_reproc_item_which_sps_pkg_pid_v2_is_incorrect(
        cls, user, journal_acron_list, collection_acron_list=None
    ):
        """
        Marca para reprocessamento os ArticleProc cujo sps_pkg.pid_v2 está
        preenchido mas não corresponde ao pid do ArticleProc (migrated_data.pid).
        """
        params = {}
        if collection_acron_list:
            params["collection__acron__in"] = collection_acron_list
        if journal_acron_list:
            params["issue_proc__journal_proc__acron__in"] = journal_acron_list

        items = cls.objects.filter(
            pid__isnull=False,
            migrated_data_id__isnull=False,
            sps_pkg_id__isnull=False,
            **params,
        ).exclude(migrated_data__pid=F("sps_pkg__pid_v2"))

        marked_to_reproc = []
        failures = {}
        for item in items.iterator():
            try:
                item.updated_by = user
                item.xml_status = tracker_choices.PROGRESS_STATUS_REPROC
                item.propagate_reproc_or_todo_status()
                marked_to_reproc.append(item.pid)
            except Exception:
                failures[item.pid] = traceback.format_exc()

        response = {}
        if marked_to_reproc:
            response["marked_to_reproc"] = marked_to_reproc
        if failures:
            response["failures"] = failures
        return response

    @classmethod
    def complete_sps_pkg_ppx(cls, user, journal_proc=None, issue_proc_id_list=None):
        """
        Completa ppx dos pacotes (SPSPkg) dos ArticleProc do escopo
        informado (fascículos ou periódico); escopo é obrigatório
        """
        if issue_proc_id_list is not None:
            items = cls.objects.filter(issue_proc_id__in=issue_proc_id_list)
        elif journal_proc:
            items = cls.objects.filter(issue_proc__journal_proc=journal_proc)
        else:
            raise ValueError("ArticleProc reconciliation requires an explicit scope")
        package_ids = list(items.filter(sps_pkg__ppx__isnull=True).exclude(
            sps_pkg__isnull=True
        ).values_list("sps_pkg_id", flat=True).distinct())
        if not package_ids:
            return {"success": [], "failures": []}
        return SPSPkg.complete_ppx(user, sps_pkg_id_list=package_ids)

    @classmethod
    def complete_relations(
        cls, user, journal_proc=None, issue_proc_id_list=None
    ):
        """
        Completa os vínculos necessários para processar os artigos dos
        fascículos (issue_proc_id_list) ou do periódico (journal_proc):
        sps_pkg ao documento na coleção (collection_pid_v2)
        """
        params = {}
        if issue_proc_id_list:
            params["issue_proc_id__in"] = issue_proc_id_list
        elif journal_proc:
            params["issue_proc__journal_proc"] = journal_proc

        sps_pkg_id_list = cls.objects.filter(
            sps_pkg__collection_pid_v2__isnull=True,
            **params,
        ).values_list("sps_pkg_id", flat=True)
        if not sps_pkg_id_list:
            return {}
        return SPSPkg.complete_ppx(
            user,
            sps_pkg_id_list=sps_pkg_id_list,
            pkg_name_substr=None,
            pid_v2_subst=None,
        )

    @classmethod
    def delete_related_items(cls, qs):
        return qs.delete()        

    @classmethod
    def exclude_invalid_records(
        cls,
        user,
        issue_proc_id,
        delete_article_proc_which_sps_pkg_is_missing=True,
        delete_article_proc_which_is_duplicated=True,
    ):
        try:
            return cls._exclude_invalid_records(
                user,
                issue_proc_id,
                delete_article_proc_which_sps_pkg_is_missing,
                delete_article_proc_which_is_duplicated,
            )
        except Exception as e:
            return {"error": str(e), "error_type": str(type(e)), "traceback": traceback.format_exc()}

    @classmethod
    def _exclude_invalid_records(
        cls,
        user,
        issue_proc_id,
        delete_article_proc_which_sps_pkg_is_missing=True,
        delete_article_proc_which_is_duplicated=True,
    ):
        total_deletado = 0
        response = {}
        exceptions = []
        article_procs = cls.objects.filter(issue_proc_id=issue_proc_id)
        response["total_article_procs"]= article_procs.count()
        response["params"] = {
            "delete_article_proc_which_sps_pkg_is_missing": delete_article_proc_which_sps_pkg_is_missing,
            "delete_article_proc_which_is_duplicated": delete_article_proc_which_is_duplicated,            
        }

        if delete_article_proc_which_sps_pkg_is_missing:
            # 1. Remoção por falta de sps_pkg
            # Preserva itens pendentes (TODO/REPROC): sem sps_pkg é o esperado.
            to_delete = article_procs.filter(sps_pkg_id__isnull=True).exclude(
                Q(migration_status__in=tracker_choices.PROGRESS_STATUS_REGULAR_TODO)
                | Q(xml_status__in=tracker_choices.PROGRESS_STATUS_REGULAR_TODO)
                | Q(sps_pkg_status__in=tracker_choices.PROGRESS_STATUS_REGULAR_TODO)
            )
            if to_delete:
                try:
                    qtd_deleted, _ignored = cls.delete_related_items(to_delete)
                    response["total_delete_article_proc_which_sps_pkg_is_missing"] = qtd_deleted
                    total_deletado += qtd_deleted
                    # consulta novamente
                    article_procs = cls.objects.filter(
                        issue_proc_id=issue_proc_id,
                        sps_pkg_id__isnull=False,
                    )
                except Exception as e:
                    exceptions.append({
                        "action": "deleting due to missing sps_pkg",
                        "exception": traceback.format_exc()
                    })

        if delete_article_proc_which_is_duplicated:
            # 2. Remoção por duplicidade
            results = []
            multiple_values = (
                article_procs
                .filter(sps_pkg_id__isnull=False)
                .values("sps_pkg_id")
                .annotate(total=Count("id"))
                .filter(total__gt=1)
                .values_list("sps_pkg_id", flat=True)
            )
            total_delete_article_proc_which_is_duplicated = 0
            for value in list(multiple_values or []):
                data, error = cls.process_duplicated_sps_pkg(value, article_procs)
                if data:
                    results.append(data)
                    total_delete_article_proc_which_is_duplicated += data["total_deleted"]
                elif error:
                    exceptions.append(error)
            response["results"] = results
            total_deletado += total_delete_article_proc_which_is_duplicated
            response["total_delete_article_proc_which_is_duplicated"] = total_delete_article_proc_which_is_duplicated
        response["total_deleted_items"] = total_deletado
        response["exceptions"] = exceptions
        return response

    @classmethod
    def process_duplicated_sps_pkg(cls, value, article_procs):
        """
        Processa e remove duplicadas para um determinado `sps_pkg_id` (value).
        Retorna uma tupla contendo (data_dict, exception_dict).
        """
        try:
            data = {
                "value": value,
            }

            # Filtra os registros que possuem este valor específico duplicado
            duplicated_items = article_procs.filter(sps_pkg_id=value)
            data["total"] = duplicated_items.count()

            article_id = duplicated_items.filter(
                sps_pkg__article__isnull=False
            ).values_list("sps_pkg__article", flat=True)

            if article_id:
                keep = duplicated_items.order_by("-updated").first()
                to_delete = duplicated_items.exclude(id=keep.id)
            else:
                # apagar todos article_proc cujo sps_pkg__article is None
                to_delete = duplicated_items

            # Executa a deleção
            qtd_deletada, _ignored = cls.delete_related_items(to_delete)
            data["total_deleted"] = qtd_deletada
            return data, None

        except Exception as e:
            exception_data = {
                "action": "removing duplicity",
                "value": value,
                "exception": traceback.format_exc(),
            }
            return None, exception_data

    def update_sps_pkg_status(self):
        if self.sps_pkg:
            if self.sps_pkg.registered_in_core:
                self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_DONE
            else:
                self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_REPROC
        else:
            self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_BLOCKED
        self.save()

    # ── article property ──

    @property
    def journal_proc(self):
        return self.issue_proc.journal_proc

    @property
    def article(self):
        if not self.sps_pkg:
            return None
        # um Article por documento na coleção (collection_pid_v2); na falta
        # do vínculo, o Article do pacote
        try:
            return self.sps_pkg.collection_pid_v2.article
        except (AttributeError, ObjectDoesNotExist):
            return self.sps_pkg.article_set.order_by("-updated").first()

    # ── migration flow ──

    def migrate_article(self, user, force_update):
        """
        Executa as fases da migração, retomando da primeira não concluída
        (ver ``current_migration_step_status``): obtenção do XML
        (xml_status), geração do pacote SPS e registro no pid provider
        (sps_pkg_status) e registro do Article (migration_status, que só
        converge a DONE nesta última fase). As fases já concluídas (DONE)
        não são refeitas, exceto com ``force_update`` ou se todas estão
        concluídas (artigo selecionado por DONE: refaz todas).

        ``IssueProc.migrate_document_records`` (registros alterados ou
        ``docs_status`` TODO/REPROC) reseta o processo do artigo (``update``
        volta todas as fases para TODO) e o reprocessamento
        (``propagate_reproc_or_todo_status``) marca a fase inicial e as
        seguintes; nesses casos, todas as fases são refeitas.
        """
        all_steps_done = self.current_migration_step_status is None
        if force_update or all_steps_done:
            # refaz todas as fases (ex.: status=["DONE"])
            self.xml_status = tracker_choices.PROGRESS_STATUS_REPROC
            self.propagate_reproc_or_todo_status()
        xml_done = self.xml_status == tracker_choices.PROGRESS_STATUS_DONE
        if not xml_done and not self.get_xml(user):
            return None
        sps_pkg_done = self.sps_pkg_status == tracker_choices.PROGRESS_STATUS_DONE
        if not sps_pkg_done and not self.generate_sps_package(user):
            return None
        # fase final: sempre executada, pois registra o Article com o
        # pacote atual
        article = self.create_or_update_item(
            user, force_update, create_or_update_article
        )
        if not article:
            return None
        self.set_qa_ws_status(tracker_choices.PROGRESS_STATUS_TODO)
        self.set_public_ws_status(tracker_choices.PROGRESS_STATUS_TODO)
        self.save()
        return article

    def synchronize(self, user):
        try:
            self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_DOING
            self.save()
            operation = self.start(user, "synchronize to core")
            self.sps_pkg.synchronize(user, self)
            operation.finish(user, completed=self.sps_pkg.registered_in_core)
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            self.sps_pkg_status = tracker_choices.PROGRESS_STATUS_BLOCKED
            self.save()
            operation.finish(
                user, exc_traceback=exc_traceback, exception=e
            )

    def set_pid_status(self, user, pid_status):
        if pid_status and pid_status != self.pid_status:
            self.pid_status = pid_status
            self.updated_by = user
            self.save()

    # @classmethod
    # def get_total_status(cls, journal_proc_id, issue_proc_id=None):
    #     params = {}
    #     if issue_proc_id:
    #         params["issue_proc_id"] = issue_proc_id
    #     items = []
    #     for item in cls.objects.filter(issue_proc__journal_proc_id=journal_proc_id, **params).values(
    #         "xml_status",
    #         "sps_pkg_status",
    #         "migration_status",
    #         "qa_ws_status",
    #         "public_ws_status"
    #     ).annotate(
    #         total=Count("id"),
    #     ).order_by("-total"):
    #         total = item.pop("total")
    #         items.append({"total": total, "status": item})
    #     return items
    @classmethod
    def get_total_status(cls, journal_proc_id, issue_proc_id=None):
        params = {}
        if issue_proc_id:
            params["issue_proc_id"] = issue_proc_id
        return list(
            cls.objects.filter(issue_proc__journal_proc_id=journal_proc_id, **params).values(
                "xml_status",
                "sps_pkg_status",
                "migration_status",
                "qa_ws_status",
                "public_ws_status"
            ).annotate(
                total=Count("id"),
            )
        )