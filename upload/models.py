import csv
import json
import logging
import os
import sys
import zlib
from datetime import date, datetime, timedelta
from random import randint
from shutil import copyfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.contrib.admin import display
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, models, transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop, ngettext
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from packtools.sps.pid_provider.xml_sps_lib import XMLWithPre
from wagtail.admin.panels import FieldPanel, InlinePanel, ObjectList, TabbedInterface
from wagtail.contrib.settings.models import BaseGenericSetting, register_setting
from wagtail.models import Orderable
from wagtailautocomplete.edit_handlers import AutocompletePanel

from article import choices as article_choices
from article.models import Article, RequestArticleChange
from collection import choices as collection_choices
from collection.models import Collection
from core.forms import CoreAdminModelForm
from core.models import CommonControlField
from core.widgets import ReadOnlyPrettyJSONWidget
from journal.exceptions import JournalCurrentCollectionsError
from journal.models import JournalCollection
from package import choices as package_choices
from package.models import SPSPkg, update_zip_file
from pid_provider.models import PidProviderXML
from proc.models import IssueProc, Operation
from proc.source_core_api import IssueDataChecker
from team.models import CollectionTeamMember, get_user_membership_ids
from upload import choices, flow_checks
from upload.authorization import user_can_act_on_package
from upload.forms import (
    PackageDecisionForm,
    PackageZipForm,
    UploadValidatorForm,
    XMLErrorReportForm,
)
from upload.panels import ReportFilePanel, ReportTitlePanel, decision_panels
from upload.permissions import (
    ACCESS_PACKAGES,
    ASSIGN_PACKAGE,
    FINISH_DEPOSIT,
    PUBLISH_PACKAGE,
    REPUBLISH_PACKAGE,
    REQUEST_CORRECTION,
)
from upload.publication_results import (
    PUBLICATION_ATTEMPT_PREFIX,
    PUBLICATION_DISPATCH,
    PUBLICATION_BLOCKED,
    PUBLICATION_FAILED,
    PUBLICATION_PUBLISHED,
    PUBLICATION_QUEUED,
    PUBLICATION_UNAVAILABLE,
    PUBLICATION_UNCONFIRMED,
    PUBLICATION_UNRELEASED,
    PUBLICATION_UNVERIFIED,
    publication_error_metadata,
)
from upload.querysets import (
    DOCUMENT_WORK_STATUS_BY_PACKAGE_STATUS,
    current_exceptional_publication_approval,
    get_scoped_package_queryset,
    review_assignee_queryset,
    with_document_work_status,
    xml_review_findings,
)
from upload.utils import file_utils
from upload.utils.zip_pkg import PkgZip

PUBLICATION_STATES_ALLOWING_RESUBMISSION = (
    choices.PACKAGE_STATUS_READY_TO_PREVIEW,
    choices.PACKAGE_STATUS_PREVIEW,
    choices.PACKAGE_STATUS_READY_TO_PUBLISH,
    choices.PACKAGE_STATUS_PUBLISHED,
)
MAX_BLOCKING_VALIDATION_MESSAGES = 20
DELEGATION_EVENT = "delegate_review"
NEWER_DOCUMENT = _(
    "A newer version of this document has already been accepted. Open the latest document instead."
)

PUBLISHED_PUBLICATION_STATES = {
    PUBLICATION_PUBLISHED,
    PUBLICATION_UNAVAILABLE,
    PUBLICATION_UNVERIFIED,
}
DIAGNOSTIC_PUBLICATION_STATES = {
    PUBLICATION_FAILED,
    PUBLICATION_BLOCKED,
    PUBLICATION_UNCONFIRMED,
    PUBLICATION_UNAVAILABLE,
}

User = get_user_model()


class UploadProcResult(Operation, Orderable):
    proc = ParentalKey("Package", related_name="upload_proc_result")

    @property
    def decision_display(self):
        detail = self.detail or {}
        decision = detail.get("decision")
        return dict(choices.QA_DECISION).get(
            decision, detail.get("decision_label") or decision
        )

    def publication_diagnostic(self, result):
        category = result.get("error_category", "unknown")
        reason = choices.PUBLICATION_FAILURE_REASONS.get(
            category,
            _("The publication failed, but its cause could not be determined."),
        )
        guidance = choices.PUBLICATION_FAILURE_GUIDANCE.get(
            category,
            _(
                "Check the destination and ask support to review this attempt before retrying."
            ),
        )
        if result.get("state") == PUBLICATION_UNAVAILABLE:
            reason = _("Publication succeeded, but the availability check failed.")
            guidance = _(
                "Wait a few minutes and check availability again. If the pages "
                "remain unavailable, contact support."
            )
        status = result.get("status_code")
        technical = (
            f"HTTP {status}"
            if isinstance(status, int)
            and not isinstance(status, bool)
            and 100 <= status <= 599
            else _("No safe technical details were recorded.")
        )

        return {
            "reason": reason,
            "guidance": guidance,
            "stage": choices.PUBLICATION_STAGE_LABELS.get(
                result.get("stage"), _("Publication")
            ),
            "technical": technical,
            "created": self.created,
        }


def merge_collections(*groups):
    """Coleções dos grupos, sem repetição, em ordem de acrônimo"""
    collections = {}
    for group in groups:
        for collection in group or []:
            collections.setdefault(collection.acron, collection)
    return [collections[acron] for acron in sorted(collections)]


def calculate_percentage(value, total):
    if total:
        return round(value * 100 / total, 2)
    return 0


def _get_numbers():
    return {
        "total_blocking": 0,
        "total_critical": 0,
        "total_error": 0,
        "total_warning": 0,
    }


def report_datetime():
    return datetime.utcnow().strftime("%Y-%d-%m-%H%M%S")


def upload_package_directory_path(instance, filename):
    name, ext = os.path.splitext(filename)
    try:
        xml_name = instance.name
    except AttributeError:
        xml_name = instance.package.name

    subdirs = (xml_name or name).split("-")
    subdir_xml_name = "/".join(subdirs)

    return f"upload/{subdir_xml_name}/{ext[1:]}/{filename}"


def get_issue_proc_in_collection(issue, collection):
    """IssueProc do fascículo na coleção, com o PID do fascículo preenchido"""
    return (
        IssueProc.objects.filter(issue=issue, collection=collection, pid__isnull=False)
        .exclude(pid="")
        .select_related("collection", "journal_proc")
        .first()
    )


def get_issue_procs_in_collections(issue, collections):
    """
    IssueProc do fascículo, com o PID do fascículo, em cada coleção.

    Todas as coleções são avaliadas, sem interrupção.

    Returns:
        (issue_procs, errors): IssueProc na ordem das coleções e os motivos
        das coleções em que o fascículo não tem PID
    """
    issue_procs = []
    errors = []
    for collection in collections:
        issue_proc = get_issue_proc_in_collection(issue, collection)
        if issue_proc:
            issue_procs.append(issue_proc)
        else:
            errors.append(
                ValueError(
                    _("The issue {} has no PID for the collection {}").format(
                        issue, collection.acron
                    )
                )
            )
    return issue_procs, errors


def identify_package_collections(journal, issue, date=None):
    """
    Coleções do pacote, identificadas na recepção do XML: aquelas em que o
    periódico do XML está ativo (vigente) na data da recepção e em que o
    fascículo tem PID na coleção.

    O impedimento de uma coleção não impede as demais.

    Returns:
        (collections, errors): coleções ordenadas pelo acrônimo e os motivos
        das coleções excluídas (ex.: periódico sem histórico na coleção,
        fascículo sem PID na coleção)
    """
    errors = []
    try:
        collections = JournalCollection.get_current_collections(journal, date)
    except JournalCurrentCollectionsError as e:
        collections = e.current_collections
        errors.extend(e.errors)
    issue_procs, issue_errors = get_issue_procs_in_collections(issue, collections)
    errors.extend(issue_errors)
    return [item.collection for item in issue_procs], errors


class PackageZip(CommonControlField):
    verbose_name = _("Package Zip")

    file = models.FileField(
        _("Package Zip File"),
        upload_to=upload_package_directory_path,
        null=False,
        blank=False,
    )
    show_package_validations = models.BooleanField(
        _("Show package validations"),
        default=False,
        help_text=_(
            "Unchecked to be redirect to package upload. Checked to be redirect to package validation"
        ),
    )
    name = models.CharField(_("Name"), max_length=255, null=True, blank=True)

    panels = [
        FieldPanel("file"),
    ]

    base_form_class = PackageZipForm

    class Meta:
        verbose_name = _("Package")
        verbose_name_plural = _("Submitted packages")
        indexes = [
            models.Index(
                fields=[
                    "name",
                ]
            ),
        ]

    def __str__(self):
        return self.file.name

    def save_file(self, filename=None, content=None):
        if not content:
            raise ValueError("PackageZip.save_file requires content")
        filename = filename or os.path.basename(self.file.path)
        try:
            self.file.delete(save=True)
        except Exception as e:
            logging.exception(f"Unable to delete {self.file.path} {e} {type(e)}")
        self.file.save(filename, ContentFile(content))

    @property
    def xmls(self):
        for item in XMLWithPre.create(path=self.file.path):
            yield item.filename

    def split(self, user):
        pkg_zip = PkgZip(self.file.path)
        for item in pkg_zip.split():
            if item.get("error"):
                yield item
            else:
                key = item["xml_name"]
                yield {
                    "xml_name": key,
                    "package": Package.create_or_update(
                        user, key, self, key + ".zip", item["content"]
                    ),
                }


class Package(CommonControlField, ClusterableModel):
    pkg_zip = models.ForeignKey(
        PackageZip,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="packages",
    )
    file = models.FileField(
        _("Package File"),
        upload_to=upload_package_directory_path,
        null=False,
        blank=False,
    )
    previous_package = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="replacements",
    )
    document_root = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="document_attempts",
    )
    main_doi = models.CharField(_("DOI"), max_length=128, null=True, blank=True)
    name = models.CharField(_("SPS Package name"), max_length=40, null=True, blank=True)
    signature = models.CharField(_("Signature"), max_length=32, null=True, blank=True)
    category = models.CharField(
        _("Category"),
        max_length=32,
        choices=choices.PACKAGE_CATEGORY,
        null=True,
        blank=True,
    )
    status = models.CharField(
        _("Status"),
        max_length=32,
        choices=choices.PACKAGE_STATUS_CHOICES,
        default=choices.PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION,
    )
    qa_decision = models.CharField(
        _("Quality analysis decision"),
        max_length=32,
        choices=choices.QA_DECISION,
        null=True,
        blank=True,
    )
    qa_comment = models.TextField(
        _("Quality analysis comment"),
        null=True,
        blank=True,
        help_text=_(
            "Comment the decision about the package or choose the analyst who will comment it"
        ),
    )
    analyst = models.ForeignKey(
        CollectionTeamMember,
        verbose_name=_("Analyst"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        help_text=_(
            "Choose the analyst who will decide about the package or add your decision"
        ),
    )
    sps_pkg = models.ForeignKey(
        SPSPkg,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    article = models.ForeignKey(
        "article.Article",
        verbose_name=_("Article"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    journal = models.ForeignKey(
        "journal.Journal",
        verbose_name=_("Journal"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    issue = models.ForeignKey(
        "issue.Issue",
        verbose_name=_("Issue"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    collections = models.ManyToManyField(
        Collection,
        verbose_name=_("Collections"),
        blank=True,
        related_name="upload_packages",
        help_text=_(
            "Collections in which the journal of the XML was active when the "
            "package was received"
        ),
    )
    assignee = models.ForeignKey(
        User,
        verbose_name=_("Assignee"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
    )
    expiration_date = models.DateField(_("Expiration date"), null=True, blank=True)
    numbers = models.JSONField(null=True, default=dict)
    blocking_errors = models.PositiveSmallIntegerField(
        verbose_name=_("Blocking errors"), default=0
    )
    critical_errors = models.PositiveSmallIntegerField(
        verbose_name=_("Critical errors"), default=0
    )
    xml_errors_percentage = models.DecimalField(
        verbose_name=_("Error percentual"),
        max_digits=5,
        decimal_places=2,
        default=0.00,
        help_text=_("0 to 100"),
    )
    xml_warnings_percentage = models.DecimalField(
        verbose_name=_("Warning percentual"),
        max_digits=5,
        decimal_places=2,
        default=0.00,
        help_text=_("0 to 100"),
    )
    contested_xml_errors_percentage = models.DecimalField(
        verbose_name=_("Contested XML errors (%)"),
        max_digits=5,
        decimal_places=2,
        default=0.00,
        help_text=_("0 to 100"),
    )
    declared_impossible_to_fix_percentage = models.DecimalField(
        verbose_name=_("XML errors impossible to fix (%)"),
        max_digits=5,
        decimal_places=2,
        default=0.00,
        help_text=_("0 to 100"),
    )
    order = models.PositiveIntegerField(
        verbose_name=_("Order"), default=0, null=True, blank=True
    )
    pid_v2 = models.CharField(max_length=23, null=True, blank=True)
    linked = models.ManyToManyField(
        "Package",
        verbose_name=_("Linked packages"),
        help_text=_("Linked packages which will be published only if all are approved"),
        null=True,
        blank=True,
    )

    change_requests = models.ManyToManyField(
        RequestArticleChange,
        verbose_name=_("Article change requests"),
        related_name="packages",
        blank=True,
    )
    change_role = models.CharField(
        _("Change package role"),
        max_length=8,
        choices=choices.CHANGE_PACKAGE_ROLE,
        blank=True,
        default="",
    )

    xml_review_closed_for_resubmission = models.BooleanField(default=False)

    qa_ws_status = models.CharField(
        verbose_name=_("QA publication status"),
        max_length=15,
        choices=choices.WEBSITE_STATUS,
        null=True,
        blank=True,
        default=choices.UNRELEASED,
    )
    qa_ws_pubdate = models.DateTimeField(
        verbose_name=_("QA publication date"), null=True, blank=True
    )
    public_ws_status = models.CharField(
        verbose_name=_("Production publication status"),
        max_length=15,
        choices=choices.WEBSITE_STATUS,
        null=True,
        blank=True,
        default=choices.UNRELEASED,
    )
    public_ws_pubdate = models.DateTimeField(
        verbose_name=_("Production publication date"), null=True, blank=True
    )

    panels = [
        # FieldPanel("file"),
        FieldPanel("status", read_only=True),
        FieldPanel("numbers", read_only=True),
        FieldPanel("qa_ws_status", read_only=True),
        FieldPanel("public_ws_status", read_only=True),
    ]
    edit_handler = TabbedInterface(
        [
            ObjectList(panels, heading=_("Status")),
        ]
    )
    base_form_class = CoreAdminModelForm

    class Meta:
        verbose_name = _("Package admin")
        verbose_name_plural = _("Package admin")
        permissions = (
            (FINISH_DEPOSIT, _("Can finish deposit")),
            (
                ACCESS_PACKAGES,
                _("Can access packages from all users within authorized scope"),
            ),
            (ASSIGN_PACKAGE, _("Can assign package")),
            (REQUEST_CORRECTION, _("Can request document corrections")),
            (PUBLISH_PACKAGE, _("Can publish package")),
            (REPUBLISH_PACKAGE, _("Can republish package")),
        )
        indexes = [
            models.Index(
                fields=[
                    "pkg_zip",
                ]
            ),
            models.Index(
                fields=[
                    "category",
                ]
            ),
            models.Index(
                fields=[
                    "name",
                ]
            ),
            models.Index(
                fields=[
                    "status",
                ]
            ),
            models.Index(
                fields=[
                    "qa_decision",
                ]
            ),
            models.Index(
                fields=[
                    "xml_errors_percentage",
                ]
            ),
            models.Index(
                fields=[
                    "xml_warnings_percentage",
                ]
            ),
            models.Index(
                fields=[
                    "contested_xml_errors_percentage",
                ]
            ),
            models.Index(
                fields=[
                    "declared_impossible_to_fix_percentage",
                ]
            ),
            models.Index(
                fields=["main_doi"],
            ),
            models.Index(fields=["blocking_errors"]),
        ]

    def __str__(self):
        if self.pkg_zip and self.pkg_zip.packages.all().count() > 1:
            return f"{self.package_name} ({self.pkg_zip.name})"
        return self.package_name

    def save(self, *args, **kwargs):
        if not self.expiration_date:
            self.expiration_date = date.today() + timedelta(days=30)

        if (
            self.status == choices.PACKAGE_STATUS_PENDING_CORRECTION
            and self.article
            and not self.change_role
        ):
            # volta article.status para o status antes da submissão do pacote
            self.article.update_status(rollback=True)

        super(Package, self).save(*args, **kwargs)

    @classmethod
    def get(cls, name, pkg_zip):
        return cls.objects.get(pkg_zip=pkg_zip, name=name)

    @classmethod
    def create(cls, user, name, pkg_zip, filename, file_content):
        try:
            obj = cls()
            obj.name = name
            obj.pkg_zip = pkg_zip
            obj.creator = user
            obj.save()
            obj.save_file(filename, file_content)
            logging.info(f"Saved {obj.id}")
            return obj
        except IntegrityError:
            return cls.get(name, pkg_zip)

    @classmethod
    def create_or_update(cls, user, name, pkg_zip, filename, file_content):
        try:
            obj = cls.get(name, pkg_zip)
            obj.updated_by = user
            obj.save_file(filename, file_content)
            return obj
        except cls.DoesNotExist:
            return cls.create(user, name, pkg_zip, filename, file_content)

    def save_file(self, filename=None, content=None):
        if not content:
            raise ValueError("Package.save_file requires content")
        filename = filename or os.path.basename(self.file.path)
        try:
            self.file.delete(save=True)
        except Exception:
            pass
        self.file.save(filename, ContentFile(content))

    @property
    def package_name(self):
        if self.name:
            return self.name
        return self.file.name

    # @classmethod
    # def get(cls, pkg_id=None, article=None):
    #     if pkg_id:
    #         return cls.objects.get(pk=pkg_id)
    #     if article:
    #         return cls.objects.get(article=article)

    @property
    def effective_journal(self):
        journal = self.journal
        if journal is None and self.issue_id:
            journal = self.issue.journal
        if journal is None and self.article_id:
            journal = self.article.journal
        return journal

    @property
    def is_published(self):
        return bool(self.article)

    @property
    def xml_with_pre(self):
        for item in XMLWithPre.create(path=self.file.path):
            return item

    @property
    def xml(self):
        try:
            return self.xml_with_pre.tostring(pretty_print=True)
        except Exception as e:
            return f"<root>Unable to read xml file: {e}</root>"

    @property
    def renditions(self):
        """
        Retorna um lista de itens com este formato
        {
            "name": name,
            "lang": item.language,
            "component_type": "rendition",
            "main": item.is_main_language,
            "sps_pkg_name": "dado ou construido ou ...",
            "path_in_zip": "",
        }
        """
        renditions = self.xml_with_pre.renditions

        with ZipFile(self.file.path) as zf:
            for rendition in renditions:
                rendition["content"] = zf.read(rendition["path_in_zip"])
                yield rendition

    def files_list(self):
        try:
            return {"files": self.xml_with_pre.files}
        except file_utils.BadPackageFileError:
            return {"files": []}

    @property
    def data(self):
        return dict(
            file=self.pkg_zip and self.pkg_zip.name,
            pkg_name=self.package_name,
            zip_name=self.pkg_zip and self.pkg_zip.name,
            status=self.status,
            category=self.category,
            journal=self.journal and self.journal.data,
            issue=self.issue and self.issue.data,
            article=self.article and self.article.data,
            assignee=str(self.assignee),
            expiration_date=self.expiration_date.isoformat()[:10],
        )

    @property
    def document_identity(self):
        article = self.article if self.article_id else None
        title = article.title_with_lang.order_by("pk").first() if article else None
        issue = self.issue or (article.issue if article else None)
        journal = (
            self.journal
            or (issue.journal if issue else None)
            or (article.journal if article else None)
        )
        official = journal.official_journal if journal else None

        return {
            "journal": str(journal) if journal else None,
            "issn_print": official.issn_print if official else None,
            "issn_electronic": official.issn_electronic if official else None,
            "issue": (
                " · ".join(filter(None, [issue.publication_year, issue.issue_folder]))
                if issue
                else None
            ),
            "document_type": article.get_article_type_display() if article else None,
            "title": strip_tags(title.text) if title and title.text else self.name,
            "identifier": self.name,
            "batch": self.pkg_zip.name if self.pkg_zip_id else None,
        }

    @property
    def work_status(self):
        status = getattr(self, "document_work_status", None)
        if status is None and self.pk:
            status = with_document_work_status(
                Package.objects.filter(pk=self.pk)
            ).values_list("document_work_status", flat=True).first()
        if status is not None:
            return status

        if self.status == choices.PACKAGE_STATUS_PENDING_CORRECTION:
            return choices.DOCUMENT_WORK_STATUS_PENDING_CORRECTION

        return DOCUMENT_WORK_STATUS_BY_PACKAGE_STATUS.get(
            self.status, choices.DOCUMENT_WORK_STATUS_NO_PENDING_WORK
        )

    def work_status_label(self):
        return choices.DOCUMENT_WORK_STATUS_LABELS.get(self.work_status, "")

    work_status_label.short_description = _("Work status")

    @property
    def editorial_label(self):
        if self.change_role == choices.CPR_ORIGINAL:
            return _("Original updated via %(category)s") % {
                "category": self.get_category_display()
            }
        if self.change_role == choices.CPR_NOTICE:
            return {
                choices.PC_ERRATUM: _("Erratum notice"),
                choices.PC_ADDENDUM: _("Addendum notice"),
                choices.PC_RETRACTION: _("Retraction notice"),
                choices.PC_PARTIAL_RETRACTION: _("Partial retraction notice"),
            }.get(self.category, self.get_category_display())
        return self.get_category_display()

    @property
    def editorial_history_label(self):
        if self.change_role == choices.CPR_ORIGINAL:
            return _("Original amended via %(category)s") % {
                "category": self.get_category_display()
            }
        return self.editorial_label

    @property
    @display(description=_("Table of contents sections"))
    def toc_sections(self):
        try:
            return str(self.article.multilingual_sections)
        except AttributeError:
            return None

    def autocomplete_label(self):
        return f"{self.package_name} {self.status}"

    @staticmethod
    def autocomplete_custom_queryset_filter(search_term: str):
        return Package.objects.filter(
            Q(pkg_zip__name__icontains=search_term)
            | Q(name__icontains=search_term)
            | Q(file__icontains=search_term)
        )

    @property
    def has_interrupted_reception(self):
        if self.status == choices.PACKAGE_STATUS_UNEXPECTED:
            return True
        return (
            self.status == choices.PACKAGE_STATUS_PENDING_CORRECTION
            and not self.sps_pkg_id
            and not self.article_id
            and self.blocking_errors > 0
            and self.qa_ws_status != choices.PUBLISHED
            and self.public_ws_status != choices.PUBLISHED
            and PkgValidationResult.objects.filter(
                report__package=self, status=choices.VALIDATION_RESULT_BLOCKING
            ).exists()
        )

    def can_receive_package(self, user):
        if not user or not user.is_authenticated or not user.is_active:
            return False
        if user.is_superuser:
            return True
        if self.creator_id != user.pk:
            return False
        journal = self.effective_journal
        journal_id = journal.pk if journal else None
        # Unknown journals are revalidated from the stored XML by the receiving path.

        return journal_id is None or journal_id in get_user_membership_ids(user).get(
            "journal_list_ids", []
        )

    def can_retry_processing(self, user):
        return self.has_interrupted_reception and self.can_receive_package(user)

    def other_document_attempts(self, article=None, name=None, journal=None):
        article_id = article.pk if article else self.article_id
        if self.document_root_id:
            identity = Q(document_root_id=self.document_root_id)
        elif article_id:
            identity = Q(article_id=article_id)
        elif self.main_doi and (journal or self.journal_id):
            identity = Q(
                main_doi__iexact=self.main_doi, journal=journal or self.journal
            )
        elif (name or self.name) and (journal or self.journal_id):
            identity = Q(name=name or self.name, journal=journal or self.journal)
        else:
            return Package.objects.none()
        return Package.objects.filter(identity).exclude(pk=self.pk)

    def has_newer_accepted_attempt(self, article=None, name=None, journal=None):
        return (
            self.other_document_attempts(article, name, journal)
            .filter(
                Q(created__gt=self.created) | Q(created=self.created, pk__gt=self.pk)
            )
            .exclude(
                status__in=(
                    choices.PACKAGE_STATUS_UNEXPECTED,
                    choices.PACKAGE_STATUS_ARCHIVED,
                )
            )
            .exists()
        )

    @classmethod
    def active_document_attempts(cls, queryset):
        """Keep the caller's scope when listing active submissions."""
        published = queryset.filter(
            document_root_id=OuterRef("document_root_id"),
            public_ws_status=choices.PUBLISHED,
        ).exclude(pk=OuterRef("pk"))
        return queryset.exclude(status=choices.PACKAGE_STATUS_ARCHIVED).annotate(
            has_published_version=Exists(published)
        )

    @classmethod
    def document_versions(cls, queryset, package):
        if package.document_root_id:
            return queryset.filter(document_root_id=package.document_root_id).order_by(
                "-created", "-pk"
            )
        return queryset.filter(pk=package.pk)

    @transaction.atomic
    def accept_document_version(self, previous_package_id=None):
        previous = Package.objects.filter(pk=previous_package_id).first()
        self.previous_package = previous
        self.document_root_id = (
            previous.document_root_id or previous.pk if previous else self.pk
        )
        if previous and not previous.document_root_id:
            Package.objects.filter(pk=previous.pk).update(document_root_id=previous.pk)
        self.save(update_fields=["previous_package", "document_root"])

        if previous:
            Package.objects.filter(pk=previous.pk).update(
                status=choices.PACKAGE_STATUS_ARCHIVED
            )

    def add_order(self, xml_order=None, xml_fpage=None):
        try:
            self.order = int(xml_order or xml_fpage)
        except (ValueError, TypeError):
            pass

    def start(self, user, name):
        # Operation.start apaga os eventos posteriores à execução anterior,
        # inclusive as decisões do analista e as confirmações de publicação.
        return UploadProcResult.create(user, self, name)

    def finish_reception(
        self, task_upload_workflow_publish_article=None, blocking_error_status=None
    ):
        """
        1. Verifica se as validações que executaram em paralelo, finalizaram
        2. Calcula os números de problemas do pacote
        3. Decide o próximo status:
        - PACKAGE_STATUS_PENDING_CORRECTION: produtor de XML tem que corrigir
        - PACKAGE_STATUS_VALIDATED_WITH_ERRORS: analista pode reavaliar e solicitar correção ou aprovar para a próxima etapa
        - PACKAGE_STATUS_READY_TO_PREVIEW: sem problemas no pacote, será avaliada a apresentação

        Retorna:
            None
        """
        if not self.is_validation_finished:
            return

        self.calculate_validation_numbers()
        self.evaluate_validation_numbers(blocking_error_status)
        self.process_system_decision(task_upload_workflow_publish_article)

    @property
    def reports(self):
        for report in self.validation_report.order_by("created").all():
            yield report.data

    @property
    def xml_info_reports(self):
        for report in self.xml_info_report.order_by("created").all():
            yield report.data

    @property
    def xml_error_reports(self):
        for report in self.xml_error_report.order_by("created").all():
            yield report.data

    @property
    def is_validation_finished(self):
        if PkgValidationResult.objects.filter(
            report__package=self, status=choices.VALIDATION_RESULT_BLOCKING
        ).exists():
            return True
        if self.xml_info_report.filter(creation=choices.REPORT_CREATION_WIP).exists():
            return False
        if self.xml_error_report.filter(creation=choices.REPORT_CREATION_WIP).exists():
            return False
        if self.validation_report.filter(creation=choices.REPORT_CREATION_WIP).exists():
            return False

        return True

    def calculate_validation_numbers(self):
        """
        Calcula o total de errors, warnings, blocking errors, etc
        """
        pkg_numbers = PkgValidationResult.get_numbers(package=self)
        xml_numbers = XMLError.get_numbers(package=self)

        total_validations = (
            XMLInfo.get_numbers(package=self).get("total")
            + xml_numbers["total"]
            + pkg_numbers["total"]
        )
        self.critical_errors = (
            pkg_numbers["total_critical"] + xml_numbers["total_critical"]
        )
        self.xml_errors_percentage = calculate_percentage(
            xml_numbers["total_error"], total_validations
        )
        self.xml_warnings_percentage = calculate_percentage(
            xml_numbers["total_warning"], total_validations
        )
        self.contested_xml_errors_percentage = calculate_percentage(
            xml_numbers["total_not-to-fix"], xml_numbers["total"]
        )
        self.declared_impossible_to_fix_percentage = calculate_percentage(
            xml_numbers["total_unable-to-fix"], xml_numbers["total"]
        )
        self.numbers = {
            "total_validations": total_validations,
            "total_xml_critical": xml_numbers["total_critical"],
            "total_xml_errors": xml_numbers["total_error"],
            "total_xml_warnings": xml_numbers["total_warning"],
            "total_contested_xml_errors": xml_numbers["total_not-to-fix"],
            "total_declared_impossible_to_fix": xml_numbers["total_unable-to-fix"],
            "total_xml_issues": xml_numbers["total"],
            "total_pkg_issues": (
                pkg_numbers["total"]
                - pkg_numbers.get("total_ok", 0)
                - pkg_numbers.get("total_info", 0)
            ),
        }
        self.blocking_errors = pkg_numbers["total_blocking"] + xml_numbers["total_blocking"]
        self.save()

    @property
    def blocking_validation_messages(self):
        """
        Reúne as mensagens bloqueantes do pacote e do XML para o resumo.
        Informa o total de apontamentos quando há mensagens além do limite.
        """
        if self.pk is None:
            return []

        results = [
            model.objects.filter(report__package=self, status=choices.VALIDATION_RESULT_BLOCKING)
            for model in (PkgValidationResult, XMLError)
        ]
        messages = []

        for findings in results:
            remaining = MAX_BLOCKING_VALIDATION_MESSAGES - len(messages)
            messages.extend(
                findings.order_by("pk").values_list("message", flat=True)[:remaining + 1]
            )

            if len(messages) > MAX_BLOCKING_VALIDATION_MESSAGES:
                total = sum(queryset.count() for queryset in results)
                return messages[:MAX_BLOCKING_VALIDATION_MESSAGES] + [
                    ngettext(
                        "%(total)d blocking finding in total.",
                        "%(total)d blocking findings in total.",
                        total,
                    ) % {"total": total}
                ]

        return messages

    def get_collections(self):
        """
        Coleções do pacote, identificadas na recepção do XML (ordenadas pelo
        acrônimo).

        Pacote recebido antes da identificação das coleções na recepção: as
        coleções do periódico.
        """
        if self.pk:
            collections = list(self.collections.order_by("acron"))
            if collections:
                return collections
        journal = self.journal
        if not journal and self.issue_id:
            journal = self.issue.journal
        if not journal and self.article_id:
            journal = self.article.journal
        if not journal:
            return []
        return list(
            Collection.objects.filter(journalcollection__journal=journal)
            .distinct()
            .order_by("acron")
        )

    def receive_collections(self, user, collections, errors=None):
        """
        Registra as coleções identificadas na recepção do XML e os motivos
        das coleções excluídas
        """
        self.collections.set(collections)
        event = self.start(user, "identify collections")
        event.finish(
            user,
            completed=not errors,
            detail={
                "collections": [collection.acron for collection in collections],
                "excluded": [str(error) for error in errors or []],
            },
        )

    def get_issue_procs(self):
        """
        IssueProc do fascículo em cada coleção do pacote

        Returns:
            (issue_procs, errors), ver get_issue_procs_in_collections
        """
        if not self.issue:
            return [], [ValueError(_("Package {} has no issue").format(self))]
        collections = self.get_collections()
        if not collections:
            return [], [ValueError(_("Package {} has no collection").format(self))]
        return get_issue_procs_in_collections(self.issue, collections)

    def get_packages_in_collections(self):
        """
        Pacote em cada coleção (PackageInCollection)

        Returns:
            (items, errors), ver get_issue_procs_in_collections
        """
        issue_procs, errors = self.get_issue_procs()
        return [PackageInCollection(self, item) for item in issue_procs], errors

    def in_collection(self, collection):
        """Pacote na coleção (PackageInCollection)"""
        issue_proc = get_issue_proc_in_collection(self.issue, collection)
        if not issue_proc:
            raise IssueProc.DoesNotExist(
                f"IssueProc does not exist: {self.issue} {collection}"
            )
        return PackageInCollection(self, issue_proc)

    @property
    def upload_validator(self):
        """Regras de validação / aceitação de cada coleção do pacote"""
        return CollectionsUploadValidator.for_collections(self.get_collections())

    def evaluate_validation_numbers(self, blocking_error_status):
        validator = self.upload_validator
        self.status = validator.get_pos_validation_status(
            self, blocking_error_status=blocking_error_status
        )
        self.save()
        if validator.has_many_collections:
            # cada coleção tem suas regras: registra a decisão de cada uma
            event = self.start(
                self.updated_by or self.creator, "evaluate collection rules"
            )
            event.finish(
                self.updated_by or self.creator,
                completed=True,
                detail=validator.get_decisions(
                    self, blocking_error_status=blocking_error_status
                ),
            )

    @property
    def has_errors(self):
        return self.numbers.get("total_xml_issues") or self.numbers.get(
            "total_pkg_issues"
        )

    @property
    def metrics(self):
        metrics = {
            "critical_errors": self.critical_errors,
            "xml_errors_percentage": self.xml_errors_percentage,
            "xml_warnings_percentage": self.xml_warnings_percentage,
            "contested_xml_errors_percentage": self.contested_xml_errors_percentage,
            "declared_impossible_to_fix_percentage": self.declared_impossible_to_fix_percentage,
        }
        metrics.update(self.numbers or {})
        # Older packages do not persist these reaction totals in numbers.
        if (
            "total_contested_xml_errors" not in metrics
            or "total_declared_impossible_to_fix" not in metrics
        ):
            reactions = XMLError.get_numbers(package=self)
            metrics.setdefault(
                "total_contested_xml_errors", reactions["total_not-to-fix"]
            )
            metrics.setdefault(
                "total_declared_impossible_to_fix", reactions["total_unable-to-fix"]
            )
        return metrics

    def get_conclusion(self):
        if self.status == choices.PACKAGE_STATUS_PENDING_CORRECTION:
            return _("The XML package needs to be fixed and sent again")

        if self.is_error_review_finished:
            metrics = self.metrics
            msgs = []
            if metrics["total_contested_xml_errors"]:
                msgs.append(
                    _("It was concluded that {} are not errors").format(
                        metrics["total_contested_xml_errors"]
                    )
                )
            if metrics["total_declared_impossible_to_fix"]:
                msgs.append(
                    _("It was concluded that {} are impossible to fix").format(
                        metrics["total_declared_impossible_to_fix"]
                    )
                )
            if not self.is_acceptable_package:
                # <!-- User must finish the error review -->
                msgs.append(_("The XML package needs to be fixed and sent again"))

            else:
                msgs.append(_("Finish the deposit"))
            return ". ".join(str(message) for message in msgs)

        if self.status == choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS:
            return _("The error review is in progress")

        return _("Review and comment the errors")

    @property
    def is_error_review_finished(self):
        if not self.pk:
            return False
        findings = flow_checks.reviewable_xml_findings(xml_review_findings(self.pk))
        return findings.exists() and not flow_checks.pending_xml_review_findings(
            findings
        ).exists()

    @property
    def summary(self):
        data = {
            "is_validation_finished": self.is_validation_finished,
            "is_error_review_finished": self.is_error_review_finished,
            "is_acceptable_package": self.is_acceptable_package,
            "conclusion": self.get_conclusion(),
            "status": self.status,
        }
        data.update(self.metrics)
        return data

    @property
    def is_acceptable_package(self):
        return self.upload_validator.is_acceptable_package(self)

    def get_errors_report_content(self):
        filename = self.name + f"-{report_datetime()}-errors.csv"

        content = None
        fieldnames = ["package"]
        fieldnames.extend(XMLError.cols)

        with TemporaryDirectory() as targetdir:
            target = os.path.join(targetdir, filename)

            with open(target, "w", newline="") as csvfile:
                writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
                writer.writeheader()

                for row in PkgValidationResult.rows(self, fieldnames):
                    writer.writerow(row)

                for row in XMLError.rows(self, fieldnames):
                    writer.writerow(row)

            # saved optimised
            with open(target, "rb") as fp:
                content = fp.read()

        return {"content": content, "filename": filename, "columns": fieldnames}

    @property
    def article_change_requests(self):
        query = Q(packages=self)
        if self.article_id:
            query |= Q(article_id=self.article_id)
        return (
            RequestArticleChange.objects.filter(query)
            .select_related("creator", "article", "submission")
            .order_by("-created", "-pk")
            .distinct()
        )

    def bind_change_request(self, change_request, role):
        self.change_requests.add(change_request)
        self.change_role = role
        self.category = change_request.change_type
        fields = {"change_role": role, "category": self.category}
        if role == choices.CPR_ORIGINAL:
            self.article = change_request.article
            fields["article_id"] = change_request.article_id

        # Avoid save() rolling back the article status during editorial preparation.
        type(self).objects.filter(pk=self.pk).update(**fields)

    @property
    def change_publication_packages(self):
        members = {self.pk}
        while True:
            request_ids = RequestArticleChange.objects.filter(
                packages__pk__in=members,
                submission_id=self.pkg_zip_id,
            ).values_list("pk", flat=True)
            related = set(Package.objects.filter(
                change_requests__pk__in=request_ids,
                pkg_zip_id=self.pkg_zip_id,
            ).values_list("pk", flat=True))
            if related <= members:
                return Package.objects.filter(pk__in=members).order_by("pk")
            members.update(related)

    @property
    def is_change_group_approved(self):
        return not self.change_publication_packages.exclude(
            qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
            status__in=(
                choices.PACKAGE_STATUS_READY_TO_PUBLISH,
                choices.PACKAGE_STATUS_PUBLISHED,
            ),
        ).exists()

    def validate_change_publication(self, require_group_approval=True):
        if not self.change_role:
            return
        requests = self.change_requests.all()
        states = [article_choices.RCS_RECEIVED]
        if self.public_ws_status == choices.PUBLISHED:
            if Package.objects.filter(
                article_id=self.article_id,
                public_ws_status=choices.PUBLISHED,
                pk__gt=self.pk,
            ).exists():
                raise ValidationError(_("Republish the latest public submission, not a previous version."))
            states.append(article_choices.RCS_COMPLETED)
        if not requests.exists() or requests.exclude(
            submission_id=self.pkg_zip_id,
            status__in=states,
        ).exists():
            raise ValidationError(_("Publication requires the current, received article change request."))
        if (
            require_group_approval
            and self.requires_group_approval
            and not self.is_change_group_approved
        ):
            raise ValidationError(
                _("Approve the notice and all updated originals before publication in Production.")
            )

    @property
    def requires_group_approval(self):
        return self.change_requests.exclude(
            change_type=article_choices.RCT_UPDATE
        ).exists()

    @property
    def is_manual_publication_approved(self):
        if self.requires_group_approval:
            return self.is_change_group_approved
        return (
            self.qa_decision == choices.PACKAGE_STATUS_READY_TO_PUBLISH
            and not self.linked.exclude(
                status=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
                qa_decision=choices.PACKAGE_STATUS_READY_TO_PUBLISH,
            ).exists()
        )

    def get_automatic_publication_collections(self):
        """
        Coleções em que o pacote pode ser publicado no site público sem
        decisão manual, conforme as regras de cada coleção
        """
        if self.qa_decision == choices.PACKAGE_STATUS_READY_TO_PUBLISH:
            return []
        if flow_checks.requires_joint_publication_decision(self):
            return []
        return self.upload_validator.get_automatic_publication_collections(self)

    @property
    def can_publish_automatically(self):
        return bool(self.get_automatic_publication_collections())

    def get_published_collections(self):
        """
        Coleções em que o artigo do pacote já está publicado: as registradas
        na solicitação de mudança do pacote, quando ela foi aberta
        (RequestArticleChange.public_collections). A recepção exige a
        solicitação para atualizar um artigo público; sem ela, o artigo não
        está publicado.

        Um artigo publicado sempre pode ser atualizado, ainda que o pacote
        tenha defeitos que as regras da coleção não aceitam: barrar a
        atualização poderia impedir correções importantes. Vale para todo
        o grupo da mudança (original e nota).

        Solicitação sem coleções registradas (anterior à separação por
        coleção): todas as coleções do pacote.
        """
        requests = list(
            self.change_requests.filter(was_public=True).prefetch_related(
                "public_collections"
            )
        )
        if not requests:
            return []
        acrons = set()
        for request in requests:
            collections = list(request.public_collections.all())
            if not collections:
                return list(self.get_collections())
            acrons.update(collection.acron for collection in collections)
        return [
            collection
            for collection in self.get_collections()
            if collection.acron in acrons
        ]

    def get_manual_publication_collections(
        self, *, allow_exceptional_publication=False
    ):
        """Determina as coleções elegíveis para publicação manual em produção."""
        eligible = self.upload_validator.get_manual_publication_collections(
            self, allow_exceptional_publication=allow_exceptional_publication
        )
        if allow_exceptional_publication:
            return eligible
        return merge_collections(eligible, self.get_published_collections())

    def get_current_exceptional_publication_approval(self):
        """
        Consulta a aprovação excepcional enquanto a decisão do pacote
        for publicar em produção.
        """
        if self.qa_decision != choices.PACKAGE_STATUS_READY_TO_PUBLISH:
            return None
        return current_exceptional_publication_approval(self.pk).first()

    def get_collections_with_current_exceptional_approval(self):
        """
        Retorna as coleções elegíveis entre as registradas na aprovação.
        Retorna None se não houver aprovação vigente ou uma lista vazia
        se houver aprovação e nenhuma das coleções puder publicar.
        """
        approval = self.get_current_exceptional_publication_approval()
        if approval is None:
            return None

        return self.upload_validator.get_manual_publication_collections(
            self, approved_acronyms=set(approval.detail["public_collections"])
        )

    def get_public_publication_collections(self):
        """
        Restringe a publicação excepcional às coleções da aprovação vigente.
        Nas demais publicações, inclui as coleções que já publicaram o artigo.
        """
        manual = self.is_manual_publication_approved
        if manual:
            approved = self.get_collections_with_current_exceptional_approval()
            if approved is not None:
                return approved

        if flow_checks.requires_exceptional_publication_approval(self):
            return []
        if manual:
            return self.get_manual_publication_collections()

        return merge_collections(
            self.get_automatic_publication_collections(),
            self.get_published_collections(),
        )

    def get_collection_websites(self, websites):
        """
        Sites solicitados (websites) em cada coleção do pacote (acrônimo:
        sites): o site público somente nas coleções cujas regras permitem
        ou em que o artigo já está publicado
        (get_public_publication_collections)
        """
        public_acrons = None
        collection_websites = {}
        for collection in self.get_collections():
            selected = []
            for website in websites or []:
                if website == flow_checks.PUBLIC:
                    if public_acrons is None:
                        public_acrons = {
                            item.acron
                            for item in self.get_public_publication_collections()
                        }
                    if collection.acron not in public_acrons:
                        continue
                selected.append(website)
            collection_websites[collection.acron] = selected
        return collection_websites

    def can_delegate_review(self, user):
        return (
            self.status in choices.REVIEW_STATUSES
            and self.is_validation_finished
            and get_scoped_package_queryset(user, ASSIGN_PACKAGE)
            .filter(pk=self.pk)
            .exists()
        )

    @classmethod
    @transaction.atomic
    def delegate_review(cls, user, package_id, reviewer_id, instructions):
        package = (
            cls.objects.select_for_update()
            .filter(
                pk__in=get_scoped_package_queryset(user, ASSIGN_PACKAGE).values("pk"),
                pk=package_id,
            )
            .first()
        )

        if package is None:
            raise PermissionDenied
        if not package.can_delegate_review(user):
            raise PermissionDenied

        reviewer = review_assignee_queryset(package).filter(pk=reviewer_id).first()
        if reviewer is None:
            raise ValidationError(
                _("Choose an active reviewer eligible for this document.")
            )

        previous_assignee = package.assignee

        package.assignee = reviewer
        package.updated_by = user
        package.save(update_fields=["assignee", "updated_by", "updated"])

        event = UploadProcResult.create(user, package, DELEGATION_EVENT)
        event.finish(
            user,
            completed=True,
            detail={
                "previous_assignee_id": (
                    previous_assignee.pk if previous_assignee else None
                ),
                "previous_assignee": (
                    str(previous_assignee) if previous_assignee else None
                ),
                "assignee_id": reviewer.pk,
                "assignee": str(reviewer),
                "comment": instructions,
            },
        )

        return package

    @property
    def has_declared_xml_corrections(self):
        return flow_checks.findings_marked_for_correction(
            xml_review_findings(self.pk)
        ).exists()

    @property
    def xml_review_is_closed(self):
        return flow_checks.is_xml_review_closed(
            self.xml_review_closed_for_resubmission, self.critical_errors
        )

    @property
    def can_finish_deposit(self):
        if self.xml_review_is_closed:
            return False
        if self.status == choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS:
            findings = xml_review_findings(self.pk)
            return (
                flow_checks.has_blocking_errors(self)
                or flow_checks.reviewable_xml_findings(findings).exists()
                or not findings.exists()
            )
        return (
            self.status in PUBLICATION_STATES_ALLOWING_RESUBMISSION
            and self.has_declared_xml_corrections
        )

    @transaction.atomic
    def finish_deposit(self, task_upload_workflow_publish_article):
        self.refresh_from_db(from_queryset=Package.objects.select_for_update())
        if not self.can_finish_deposit:
            return False

        if self.has_declared_xml_corrections:
            self.xml_review_closed_for_resubmission = True
            update_fields = ["xml_review_closed_for_resubmission", "updated"]
            if self.status == choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS:
                self.status = choices.PACKAGE_STATUS_PENDING_CORRECTION
                update_fields.append("status")
            self.save(update_fields=update_fields)
            return True

        if self.status != choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS:
            return False

        if (
            self.qa_decision != choices.PACKAGE_STATUS_PENDING_CORRECTION
            and not flow_checks.has_blocking_errors(self)
        ):
            findings = xml_review_findings(self.pk)
            if flow_checks.pending_xml_review_findings(findings).exists():
                return False
            if self.is_acceptable_package:
                self.process_system_decision(task_upload_workflow_publish_article)
                return True
            if not findings.exists():
                return False

        self.status = choices.PACKAGE_STATUS_PENDING_CORRECTION
        self.save(update_fields=["status", "updated"])
        return True

    def process_system_decision(self, task_upload_workflow_publish_article):
        """
        Decide a publicação sem intervenção manual: QA em todas as coleções
        do pacote; site público somente nas coleções cujas regras permitem a
        publicação automática
        """
        if not flow_checks.is_ready_for_system_decision(
            self, task_upload_workflow_publish_article
        ):
            return

        user = self.updated_by or self.creator
        event = None
        detail = {"qa": True, "public": False}
        try:
            event = self.start(user, "process_system_decision")
            public_collections = self.get_automatic_publication_collections()
            public = bool(public_collections)
            detail["public"] = public
            detail["public_collections"] = [item.acron for item in public_collections]
            detail["release"] = self.upload_validator.release
            response = self.prepare_to_publish(
                user, qa=True, public=public, public_collections=public_collections
            )
            detail.update(response or {})

            self.update_status_and_add_comments(
                user, response.get("result"), response.get("new_status")
            )
            event.finish(user, completed=True, detail=detail)

            self.run_task_upload_workflow_publish_article(
                user,
                task_upload_workflow_publish_article,
                response.get("websites") or [],
                True,
                True,
                collection_websites=response.get("collections"),
            )
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            if event:
                event.finish(
                    user,
                    completed=False,
                    exception=e,
                    exc_traceback=exc_traceback,
                    detail=detail,
                )

    def validate_exceptional_publication_decision(self, user, critical_approval_reason):
        if not user_can_act_on_package(user, PUBLISH_PACKAGE, self):
            raise PermissionDenied
        if not (self.qa_comment or "").strip():
            raise ValidationError(_("Justify your decision about the package"))
        if critical_approval_reason not in dict(choices.CRITICAL_APPROVAL_REASONS):
            raise ValidationError(_("Reason for exceptional approval"))

    def process_qa_decision(
        self,
        user,
        task_upload_workflow_publish_article=None,
        force_journal_publication=None,
        force_issue_publication=None,
        *,
        critical_approval_reason=None,
    ):
        qa_decision = self.qa_decision
        try:
            operation = UploadProcResult.create(user, self, "process_qa_decision")
            detail = {
                "decision": self.qa_decision,
                "decision_label": str(self.get_qa_decision_display()),
                "comment": self.qa_comment,
                "assignee_id": self.assignee_id,
                "assignee": str(self.assignee) if self.assignee else None,
            }
            logging.info(f"process_qa_decision: {self.qa_decision}")

            if self.qa_decision == choices.PACKAGE_STATUS_PENDING_CORRECTION:
                self.update_status_and_add_comments(user, {}, self.qa_decision)
                operation.finish(user, completed=True, detail=detail)

            elif flow_checks.is_decision_to_publish(self.qa_decision):
                if not self.is_validation_finished:
                    raise ValidationError(_("Package validation has not finished."))
                if (
                    self.qa_decision == choices.PACKAGE_STATUS_READY_TO_PREVIEW
                    and flow_checks.has_blocking_errors(self)
                ):
                    raise ValidationError(self.blocking_validation_messages or [_("Blocking errors")])

                qa = self.qa_decision == choices.PACKAGE_STATUS_READY_TO_PREVIEW
                public_collections = None
                is_exceptional_approval = flow_checks.is_exceptional_publication_decision(
                    self, qa_decision, critical_approval_reason
                )
                if is_exceptional_approval:
                    self.validate_exceptional_publication_decision(user, critical_approval_reason)
                    detail["critical_approval_reason"] = critical_approval_reason

                if not qa:
                    public_collections = self._select_production_destinations(
                        detail, is_exceptional_approval
                    )
                    if flow_checks.requires_joint_publication_decision(self):
                        self._record_joint_publication_approval()

                public = not qa and self.is_manual_publication_approved
                if not qa and not public:
                    detail["waiting_for_related_packages"] = True
                    if is_exceptional_approval:
                        detail["exceptional_publication_approved"] = True
                    operation.finish(user, completed=True, detail=detail)
                    return True

                response = self.prepare_to_publish(
                    user,
                    qa,
                    public,
                    force_update=True,
                    public_collections=public_collections,
                    allow_exceptional_publication=is_exceptional_approval,
                )
                if is_exceptional_approval and flow_checks.PUBLIC not in (
                    response.get("websites") or []
                ):
                    detail.update(response)
                    raise ValidationError(
                        _("The rules of the package collections do not allow its publication")
                    )
                self.update_status_and_add_comments(
                    user, response.get("result"), response.get("new_status")
                )

                detail.update(response or {})
                if is_exceptional_approval:
                    detail["exceptional_publication_approved"] = True
                operation.finish(user, completed=True, detail=detail)

                self.run_task_upload_workflow_publish_article(
                    user,
                    task_upload_workflow_publish_article,
                    response.get("websites") or [],
                    force_journal_publication,
                    force_issue_publication,
                    collection_websites=response.get("collections"),
                )

            elif flow_checks.is_decision_to_depublish(self.qa_decision):
                # TODO
                detail["error"] = "not implemented"

                operation.finish(user, completed=False, detail=detail)
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            operation.finish(
                user,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
                detail=detail,
            )
            return False
        if qa_decision == self.qa_decision:
            return True
        return False

    def _select_production_destinations(self, detail, exceptional):
        """Seleciona as coleções elegíveis e registra os destinos no histórico da decisão."""
        collections = self.get_manual_publication_collections(
            allow_exceptional_publication=exceptional
        )

        detail["public_collections"] = [item.acron for item in collections]
        detail["published_collections"] = [
            item.acron for item in self.get_published_collections()
        ]

        if not collections:
            detail["collection_decisions"] = self.upload_validator.get_decisions(self)
            raise ValidationError(
                _("The rules of the package collections do not allow its publication")
            )

        return collections

    def _record_joint_publication_approval(self):
        """Registra a aprovação do pacote antes de verificar se o grupo pode publicar."""
        self.validate_change_publication(require_group_approval=False)
        self.status = choices.PACKAGE_STATUS_READY_TO_PUBLISH
        self.save(update_fields=["status", "updated"])

    def update_status_and_add_comments(self, user, result, new_status=None):
        if new_status and new_status != self.status:
            self.status = new_status
            self.save()

        result = result or {}
        if any(result.get(key) for key in ("blocking_errors", "errors", "warnings")):
            self.register_qa_comment_as_error(user)

    def register_qa_comment_as_error(self, user, data=None):
        data = data or {}
        data.update({"qa_decision": self.qa_decision})
        report = ValidationReport.create_or_update(
            user,
            self,
            gettext_noop("QA decision report"),
            choices.VAL_CAT_QA_CONCLUSION,
            reset_validations=False,
        )
        report.add_validation_result(
            status=choices.VALIDATION_RESULT_FAILURE,
            message=self.qa_comment,
            data=data,
            subject="qa decision",
        )
        report.creation = choices.REPORT_CREATION_DONE
        report.save()

    def xml_file_changed_pub_date(self, xml_with_pre):
        """
        Atualiza data de publicação do artigo e/ou pid v2, se necessário
        """
        try:
            xml_pub_date = xml_with_pre.article_publication_date
        except Exception:
            xml_pub_date = xml_with_pre.get_complete_publication_date()
        try:
            xml_pub_date = datetime.fromisoformat(xml_pub_date)
        except Exception:
            xml_pub_date = None

        changed_date = None
        if self.article and self.article.first_publication_date:
            if xml_pub_date != self.article.first_publication_date:
                changed_date = self.article.first_publication_date
        elif not xml_pub_date:
            changed_date = datetime.utcnow()

        if changed_date:
            xml_with_pre.article_publication_date = {
                "year": changed_date.year,
                "month": changed_date.month,
                "day": changed_date.day,
            }
            return True

    def xml_file_changed_pid_v2(self, user, xml_with_pre):
        if not xml_with_pre.v2:
            if self.article and self.article.pid_v2:
                xml_with_pre.v2 = self.article.pid_v2
            else:
                self.add_pid_v2(user, xml_with_pre)
            return True

    def add_pid_v2(self, user, xml_with_pre):
        try:
            detail = None
            pid_v2_gen = None
            event = self.start(user, "add_pid_v2")
            pid_v2_gen = PidV2Generator(xml_with_pre)
            # XML depositado: PID do fascículo da 1ª coleção do pacote; o XML
            # de cada coleção recebe o pid v2 da coleção (PackageInCollection)
            issue_procs, errors = self.get_issue_procs()
            xml_with_pre.v2 = pid_v2_gen.generate(
                user,
                self.journal,
                self.issue,
                issue_pid=issue_procs[0].pid if issue_procs else None,
            )
            detail = {"pid_v2": xml_with_pre.v2, "log": pid_v2_gen.log}
            event.finish(
                user,
                completed=True,
                detail=detail,
            )
            return True
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            event.finish(
                user,
                completed=False,
                detail=detail or pid_v2_gen and pid_v2_gen.log,
                exception=e,
                exc_traceback=exc_traceback,
            )
            raise

    def check_xml_changed(self, user, xml_with_pre, public):
        try:
            event = None
            sub_events = []
            xml_changed = False

            event = self.start(user, "check_xml_changed")

            if self.xml_file_changed_pid_v2(user, xml_with_pre):
                sub_events.append(f"changed xml pid v2: {xml_with_pre.v2}")
                xml_changed = True

            if public:
                # quando o upload há falha de conexão com pid provider central,
                # o pid provider local sempre cria um pid v3
                # para não impedir a publicação em QA
                if flow_checks.requires_core_registration(xml_with_pre, self.sps_pkg):
                    xml_changed = True
                    sub_events.append(
                        f"xml pid v3: {xml_with_pre.v3}, core registration required"
                    )
                if self.xml_file_changed_pub_date(xml_with_pre):
                    xml_changed = True
                    sub_events.append(
                        f"xml pub-date changed: {xml_with_pre.article_publication_date}"
                    )
            event.finish(user, completed=True, detail=sub_events)
            return xml_changed
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            if event:
                event.finish(
                    user,
                    completed=False,
                    exception=e,
                    exc_traceback=exc_traceback,
                    detail=sub_events,
                )
            raise

    def create_or_update_article(self, user, save):
        try:
            if not self.issue:
                raise ValueError("Unable to create or update article: missing issue")
            if not self.journal:
                raise ValueError("Unable to create or update article: missing journal")

            self.article = Article.create_or_update(
                user, self.sps_pkg, self.issue, self.journal, self.order
            )

            # atualizar package.order com article.order, cujo valor position or fpage
            self.order = self.article.position
            if save:
                self.save()
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            operation = self.start(user, "create_or_update_article")
            operation.finish(
                user,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
            )

    def prepare_sps_package(
        self, user, xml_with_pre, xml_file_changed, force_update=None
    ):
        """
        Multiplica o pacote depositado: um XML / SPSPkg / Article por coleção
        do pacote (ver PackageInCollection)

        Todas as coleções são processadas; o impedimento de uma coleção não
        impede as demais. Package.sps_pkg e Package.article recebem os da
        1ª coleção preparada.

        Returns:
            (prepared, errors): PackageInCollection preparados e os motivos
            das coleções não preparadas
        """
        # Aplica-se também para um pacote de atualização de um conteúdo anteriormente migrado
        # TODO components, texts
        if xml_file_changed:
            update_zip_file(self.file.path, xml_with_pre.filename, xml_with_pre)

        items, errors = self.get_packages_in_collections()
        prepared = []
        for item in items:
            try:
                prepared.append(
                    item.prepare_sps_package(user, xml_file_changed, force_update)
                )
            except Exception as e:
                exc_type, exc_value, exc_traceback = sys.exc_info()
                item.start(user, "prepare_sps_package").finish(
                    user,
                    completed=False,
                    exception=e,
                    exc_traceback=exc_traceback,
                )
                errors.append(e)

        if prepared:
            main = prepared[0]
            self.sps_pkg = main.sps_pkg
            self.article = main.article
            if self.article:
                # package.order com article.order, cujo valor position or fpage
                self.order = self.article.position
            self.save()
        return prepared, errors

    def analyze_sps_package(
        self,
        qa,
        public,
        xml_changed,
        items=None,
        collection_errors=None,
        public_collections=None,
        allow_exceptional_publication=False,
    ):
        """
        Decide os sites de cada coleção do pacote.

        items: PackageInCollection preparados (padrão: os das coleções do
            pacote)
        collection_errors: motivos das coleções não preparadas
        public_collections: coleções em que o pacote pode ser publicado no
            site público (padrão: todas)

        Returns:
            websites: sites de pelo menos uma coleção
            collections: sites por acrônimo da coleção
        """
        blocking_errors = (
            [] if public and allow_exceptional_publication else self.blocking_validation_messages
        )

        if items is None:
            items, collection_errors = self.get_packages_in_collections()

        errors = [str(error) for error in collection_errors or []]
        ready = []
        for item in items:
            if not item.is_linked_to_collection:
                errors.append(
                    _("SPS Package was not created for {}").format(
                        item.collection_acron
                    )
                )
            elif not item.article:
                errors.append(
                    _("Article was not created for {}").format(item.collection_acron)
                )
            else:
                ready.append(item)

        if not ready:
            blocking_errors.append(_("The package has no collection ready to be published"))
            blocking_errors.extend(errors)

        if blocking_errors:
            return {
                "websites": [],
                "collections": {},
                "result": {"blocking_errors": blocking_errors},
                "new_status": choices.PACKAGE_STATUS_PENDING_CORRECTION,
            }

        result = {"blocking_errors": [], "errors": errors, "warnings": []}
        public_acrons = (
            None
            if public_collections is None
            else {collection.acron for collection in public_collections}
        )
        collection_websites = {}
        for item in ready:
            sps_pkg = item.sps_pkg
            if not sps_pkg.valid_components:
                for component in sps_pkg.components.filter(uri=None):
                    result["errors"].append(
                        _("{} is not published on MinIO ({})").format(
                            component.basename, item.collection_acron
                        )
                    )
            if not sps_pkg.valid_texts:
                result["warnings"].append(
                    _("Total of XML, PDF, HTML do not match {} ({})").format(
                        sps_pkg.texts, item.collection_acron
                    )
                )

            websites = []
            if flow_checks.requires_qa_publication(qa, xml_changed) and not self.blocking_errors:
                websites.append(flow_checks.QA)
            if public and (
                public_acrons is None or item.collection_acron in public_acrons
            ):
                if flow_checks.is_registered_in_core(sps_pkg):
                    websites.append(flow_checks.PUBLIC)
                else:
                    # blocking_errors somente para public
                    result["blocking_errors"].append(
                        _("SPS package requires PID provider registration ({})").format(
                            item.collection_acron
                        )
                    )
            collection_websites[item.collection_acron] = websites

        websites = [
            website
            for website in (flow_checks.QA, flow_checks.PUBLIC)
            if any(website in selected for selected in collection_websites.values())
        ]

        new_status = None
        if flow_checks.requires_qa_publication(
            qa, xml_changed
        ) and not flow_checks.is_editorial_pending(self.status):
            new_status = choices.PACKAGE_STATUS_READY_TO_PREVIEW
        if flow_checks.PUBLIC in websites:
            new_status = choices.PACKAGE_STATUS_READY_TO_PUBLISH

        return {
            "websites": websites,
            "collections": collection_websites,
            "result": result,
            "new_status": new_status,
        }

    def prepare_to_publish(
        self,
        user,
        qa=None,
        public=None,
        force_update=None,
        public_collections=None,
        *,
        allow_exceptional_publication=False,
    ):
        """
        Prepara o pacote para os destinos solicitados. A aprovação
        excepcional permite ignorar bloqueantes apenas em produção.
        Sem public_collections, considera todas as coleções do pacote.
        """
        # verifica se há impedimentos de tornar o artigo público
        detail = {"qa": qa, "public": public}
        if not qa and not public:
            return detail
        if public:
            self.validate_change_publication()

        try:
            event = None
            event = self.start(user, "prepare to publish")

            xml_with_pre = self.xml_with_pre

            xml_changed = self.check_xml_changed(user, xml_with_pre, public)
            prepared, errors = self.prepare_sps_package(
                user, xml_with_pre, xml_changed, force_update
            )
            result = self.analyze_sps_package(
                qa,
                public,
                xml_changed,
                items=prepared,
                collection_errors=errors,
                public_collections=public_collections,
                allow_exceptional_publication=allow_exceptional_publication,
            )

            detail.update(result)
            event.finish(user, completed=True, detail=detail)
            return detail
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            if event:
                event.finish(
                    user,
                    completed=False,
                    exception=e,
                    exc_traceback=exc_traceback,
                    detail=detail,
                )
            raise

    def publication_situation(self, purpose):
        events = getattr(self, "publication_attempts", None)
        if events is None:
            events = self.upload_proc_result.filter(
                name__startswith=PUBLICATION_ATTEMPT_PREFIX,
            ).order_by("-created", "-pk")

        website_status = (
            self.public_ws_status if purpose == "PUBLIC" else self.qa_ws_status
        )
        state = (
            PUBLICATION_PUBLISHED
            if website_status == choices.PUBLISHED
            else PUBLICATION_UNRELEASED
        )
        attempt = None
        result = None
        # cada coleção tem a sua tentativa (detail["collection_id"]): vale a
        # última de cada coleção e, se alguma não publicou, a dela, para que
        # a falha de uma coleção não fique escondida pela publicação de outra
        seen = set()
        for event in events:
            detail = event.detail or {}
            if purpose not in detail.get("websites", []):
                continue
            collection_id = detail.get("collection_id")
            if collection_id is None and seen:
                # tentativa do pacote anterior às tentativas por coleção
                break
            if collection_id in seen:
                continue
            seen.add(collection_id)
            event_result = next(
                (
                    item
                    for item in detail.get("publication", [])
                    if item["website"] == purpose
                ),
                None,
            )
            event_state = (event_result or {}).get(
                "state", detail.get("state", state)
            )
            if attempt is None or event_state not in PUBLISHED_PUBLICATION_STATES:
                attempt, result, state = event, event_result, event_state
            if collection_id is None or state not in PUBLISHED_PUBLICATION_STATES:
                break

        if attempt is None and self.status == (
            choices.PACKAGE_STATUS_READY_TO_PUBLISH
            if purpose == "PUBLIC"
            else choices.PACKAGE_STATUS_READY_TO_PREVIEW
        ):
            state = PUBLICATION_QUEUED

        return {
            "state": state,
            "is_published": state in PUBLISHED_PUBLICATION_STATES,
            "label": choices.PUBLICATION_STATE_LABELS[state],
            "attempt": attempt,
            "diagnostic": (
                attempt.publication_diagnostic(result)
                if result and state in DIAGNOSTIC_PUBLICATION_STATES
                else None
            ),
        }

    def publish(
        self,
        user,
        callable_publish,
        website_kind=None,
        api_data=None,
        force_update=None,
        content_type=None,
        bundle_id=None,
        collection=None,
    ):
        """
        collection: publica o XML / SPSPkg / Article da coleção
            (PackageInCollection)
        """
        # manter a compatibilidade com ArticleProc
        if website_kind == flow_checks.PUBLIC:
            approved_collections = self.get_collections_with_current_exceptional_approval()
            if (
                approved_collections is not None
                or flow_checks.requires_exceptional_publication_approval(self)
            ) and collection not in (approved_collections or ()):
                return {
                    "error_message": str(
                        _("Publication requires a valid exceptional approval for the collection.")
                    )
                }
        elif flow_checks.has_blocking_errors(self):
            return {"error_message": str(_("Blocking errors"))}

        operation = None
        response = {}
        detail = {}
        try:
            website_kind = website_kind or collection_choices.QA
            if website_kind == collection_choices.PUBLIC:
                self.validate_change_publication()
            detail = {
                "website_kind": website_kind,
                "force_update": force_update,
            }
            response = {}
            response.update(detail)
            target = self.in_collection(collection) if collection else self
            operation = UploadProcResult.create(
                user,
                self,
                flow_checks.get_publication_operation_name(website_kind, collection),
            )
            if api_data.get("error"):
                response = api_data
            else:
                response = callable_publish(
                    target,
                    api_data,
                    bundle_id=bundle_id,
                    is_public=True,
                )
            completed = flow_checks.is_publication_completed(response)
            response.update(detail)
            # registra a confirmação da coleção antes de avaliar se todas as
            # coleções confirmaram (update_publication_stage)
            operation.finish(user, completed=completed, detail=response)
            self.update_publication_stage(
                website_kind, completed, article=target.article, collection=collection
            )
            response["completed"] = completed
            return response
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            if operation:
                operation.finish(
                    user,
                    completed=False,
                    exception=e,
                    exc_traceback=exc_traceback,
                    detail=response,
                )
            return {"error_message": str(e), **publication_error_metadata(e)}

    def record_publication_dispatch(self, user, collection_websites, retry=None):
        """
        Registra as coleções (e os sites de cada uma) para as quais a
        publicação foi despachada. O despacho que não é nova tentativa
        inicia o ciclo de publicação: o pacote só é publicado no site quando
        todas as coleções do ciclo confirmam
        """
        event = UploadProcResult.create(user, self, PUBLICATION_DISPATCH)
        event.finish(
            user,
            completed=True,
            detail={"collection_websites": collection_websites, "retry": bool(retry)},
        )
        return event

    def get_publication_cycle(self, website_kind):
        """
        Último despacho (que não é nova tentativa) para o site e os
        acrônimos das suas coleções; (None, set()) sem despacho registrado
        """
        events = self.upload_proc_result.filter(name=PUBLICATION_DISPATCH).order_by(
            "-created", "-pk"
        )
        for event in events:
            detail = event.detail or {}
            if detail.get("retry"):
                continue
            targets = {
                acron
                for acron, websites in (detail.get("collection_websites") or {}).items()
                if website_kind in (websites or [])
            }
            if targets:
                return event, targets
        return None, set()

    def get_confirmed_publication_collections(self, website_kind, since=None):
        """
        Acrônimos das coleções em que a publicação do pacote no site foi
        confirmada (evento Package.publish on <site> (<acrônimo>)),
        a partir do despacho since
        """
        prefix = f"{flow_checks.get_publication_operation_name(website_kind)} ("
        events = self.upload_proc_result.filter(
            name__startswith=prefix, completed=True
        )
        if since is not None:
            events = events.filter(created__gte=since.created)
        return {
            name[len(prefix) : -1] for name in events.values_list("name", flat=True)
        }

    def get_pending_publication_collections(self, website_kind):
        """
        Acrônimos das coleções do ciclo de publicação no site ainda sem
        confirmação; None sem ciclo registrado (publicação anterior ao
        registro do despacho)
        """
        event, targets = self.get_publication_cycle(website_kind)
        if event is None:
            return None
        return targets - self.get_confirmed_publication_collections(
            website_kind, since=event
        )

    def is_publication_confirmed_in_all_collections(
        self, website_kind, collection=None
    ):
        """
        Todas as coleções do ciclo confirmaram a publicação no site
        (collection: coleção que acaba de confirmar)
        """
        pending = self.get_pending_publication_collections(website_kind)
        if pending is None:
            return True
        if collection is not None:
            pending.discard(collection.acron)
        return not pending

    def get_pending_collection_websites(self, websites):
        """
        Nova tentativa: sites de cada coleção (acrônimo: sites) em que a
        publicação ainda não foi confirmada; a coleção que confirmou não
        recebe a publicação de novo. Sem ciclo registrado para o site, os
        sites decididos para cada coleção (get_collection_websites).
        Com erro crítico, a aprovação excepcional e as regras atuais
        continuam obrigatórias mesmo quando já houve despacho.
        """
        decided = self.get_collection_websites(websites)
        pending = {
            kind: self.get_pending_publication_collections(kind) for kind in websites
        }
        if self.critical_errors and pending.get(flow_checks.PUBLIC) is not None:
            pending[flow_checks.PUBLIC].intersection_update(
                acron for acron, sites in decided.items() if flow_checks.PUBLIC in sites
            )

        result = {}
        for collection in self.get_collections():
            acron = collection.acron
            result[acron] = [
                kind
                for kind in websites
                if (
                    kind in decided.get(acron, [])
                    if pending[kind] is None
                    else acron in pending[kind]
                )
            ]
        return result

    def update_publication_stage(
        self, website_kind, completed, article=None, collection=None
    ):
        """
        Estabele o próxim estágio, após ser publicado no QA ou no Público

        article: Article da coleção publicada (padrão: self.article)
        collection: coleção que confirmou a publicação; o pacote só passa ao
            próximo estágio (e a solicitação de mudança só é concluída)
            quando todas as coleções do ciclo de publicação confirmam
        """
        if (
            completed
            and collection is not None
            and not self.is_publication_confirmed_in_all_collections(
                website_kind, collection
            )
        ):
            # o artigo da coleção está publicado; o pacote aguarda as demais
            if article and website_kind == collection_choices.PUBLIC:
                article.update_status(new_status=article_choices.AS_PUBLISHED)
            elif article and flow_checks.updates_article_status_on_qa(self):
                article.update_status(new_status=article_choices.AS_PREPARE_TO_PUBLISH)
            return

        articles = [item for item in (self.article, article) if item]
        articles = list({item.pk: item for item in articles}.values())
        if completed:
            status = choices.PUBLISHED

            if website_kind == collection_choices.QA:
                self.qa_ws_status = status
                self.qa_ws_pubdate = datetime.utcnow()
                if flow_checks.should_mark_as_preview_after_qa(self):
                    self.status = choices.PACKAGE_STATUS_PREVIEW
                self.save()
                if flow_checks.updates_article_status_on_qa(self):
                    for item in articles:
                        item.update_status(
                            new_status=article_choices.AS_PREPARE_TO_PUBLISH
                        )
            elif website_kind == collection_choices.PUBLIC:
                self.public_ws_status = status
                self.public_ws_pubdate = datetime.utcnow()
                self.status = choices.PACKAGE_STATUS_PUBLISHED
                self.save()
                for item in articles:
                    item.update_status(new_status=article_choices.AS_PUBLISHED)
                for change_request in self.change_requests.all():
                    change_request.complete_if_published(self.updated_by or self.creator)

    def run_task_upload_workflow_publish_article(
        self,
        user,
        task_upload_workflow_publish_article,
        websites,
        force_journal_publication,
        force_issue_publication,
        collection_websites=None,
    ):
        """
        collection_websites: sites decididos para cada coleção do pacote
            (acrônimo: sites); sem ele, todas as coleções recebem websites
        """
        if not websites:
            return

        kwargs = dict(
            user_id=user.id,
            username=user.username,
            websites=websites,
            article_proc_id=None,
            upload_package_id=self.id,
            force_journal_publication=force_journal_publication,
            force_issue_publication=force_issue_publication,
        )
        if collection_websites is not None:
            kwargs["collection_websites"] = collection_websites
        task_upload_workflow_publish_article.apply_async(kwargs=kwargs)
        if flow_checks.PUBLIC in websites:
            members = (
                self.change_publication_packages.exclude(pk=self.pk)
                if self.change_role else self.linked.all()
            )
            for item in members:
                task_upload_workflow_publish_article.apply_async(
                    kwargs=dict(
                        user_id=user.id,
                        username=user.username,
                        websites=websites,
                        article_proc_id=None,
                        upload_package_id=item.id,
                        # as regras de cada coleção do pacote vinculado
                        collection_websites=item.get_collection_websites(websites),
                    )
                )


class QAPackage(Package):
    """
    XML validated with errors
    QA can approve or reject

    """

    panels = decision_panels()
    edit_handler = ObjectList(panels)
    base_form_class = PackageDecisionForm

    class Meta:
        proxy = True
        verbose_name = _("Quality control admin")
        verbose_name_plural = _("Quality control admin")


class ReadyToPublishPackage(Package):
    """
    Package ready to publish
    """

    panels = decision_panels()
    edit_handler = ObjectList(panels)

    base_form_class = PackageDecisionForm

    class Meta:
        proxy = True
        verbose_name = _("Publication admin")
        verbose_name_plural = _("Publication admin")


class BaseValidationResult(CommonControlField):

    subject = models.CharField(
        _("Subject"),
        null=True,
        blank=True,
        max_length=128,
        help_text=_("Item being analyzed"),
    )
    data = models.JSONField(_("Data"), default=dict, null=True, blank=True)
    message = models.TextField(_("Message"), null=True, blank=True)
    status = models.CharField(
        _("Result"),
        max_length=8,
        choices=choices.VALIDATION_RESULT,
        default=choices.VALIDATION_RESULT_UNKNOWN,
        null=True,
        blank=True,
    )

    base_form_class = CoreAdminModelForm
    panels = [
        FieldPanel("subject", read_only=True),
        FieldPanel("status", read_only=True),
        FieldPanel("message", read_only=True),
        FieldPanel("data", widget=ReadOnlyPrettyJSONWidget()),
    ]

    cols = ("status", "subject", "message", "data")
    # autocomplete_search_field = "subject"

    # def autocomplete_label(self):
    #     return self.row

    # def __str__(self):
    #     return "-".join(
    #         [
    #             self.subject,
    #             self.status,
    #         ]
    #     )

    class Meta:
        abstract = True
        verbose_name = _("Validation result")
        verbose_name_plural = _("Validation results")
        indexes = [
            models.Index(
                fields=[
                    "subject",
                ]
            ),
            models.Index(
                fields=[
                    "status",
                ]
            ),
        ]

    @classmethod
    def create(cls, subject=None, status=None, message=None, data=None, creator=None):
        val_res = cls()
        val_res.subject = subject
        val_res.status = status
        val_res.message = message
        val_res.data = data
        val_res.creator = creator
        val_res.save()

        return val_res

    def update(self, status=None, message=None, data=None, updated_by=None):
        self.status = status
        self.message = message
        self.data = data
        self.updated_by = updated_by
        self.save()

    @property
    def row(self):
        # subject = group
        # message = advice
        try:
            json.dumps(self.data)
            data = self.data
        except Exception:
            data = str(self.data)
        return dict(
            subject=self.subject,
            status=self.status,
            message=self.message,
            data=data,
        )

    @classmethod
    def get_numbers(cls, package, report=None):
        params = {}
        if report:
            params["report"] = report
        else:
            params["report__package"] = package

        items = _get_numbers()
        for item in (
            cls.objects.filter(**params).values("status").annotate(total=Count("id"))
        ):
            items["total_" + item["status"].lower()] = item["total"]
        items["total"] = sum(items.values())
        logging.info(f"BaseValidationResult.get_numbers : {items}")

        return items

    @classmethod
    def rows(cls, package, fieldnames):
        for item in cls.objects.filter(report__package=package).iterator():
            data = {}
            data.update(item.row)
            data["package"] = package.package_name
            data["report"] = item.report.title
            yield {k: data.get(k) or "" for k in fieldnames}


class BaseXMLValidationResult(BaseValidationResult):
    # BaseValidationResult.status = response (ok -> success, 'error' -> failure)
    # BaseValidationResult.subject = item do resultado de validação do packtools
    # BaseValidationResult.message = message
    # BaseValidationResult.data = data

    # attribute = sub_item do resultado de validação do packtools
    # '@content-type="https://credit.niso.org/contributor-roles/*'
    attribute = models.CharField(
        _("Sub-item being analyzed"), null=True, blank=True, max_length=64
    )
    # focus = title do resultado de validação do packtools
    focus = models.CharField(_("Focus on"), null=True, blank=True, max_length=128)
    # validation_type = packtools validation_type
    validation_type = models.CharField(
        _("Validation type"),
        max_length=16,
        null=False,
        blank=False,
    )
    # geralemente article / sub-article e id
    parent = models.CharField(_("XML element"), null=True, blank=True, max_length=11)
    parent_id = models.CharField(
        _("XML element identifier"), null=True, blank=True, max_length=13
    )
    parent_article_type = models.CharField(
        "@article-type", null=True, blank=True, max_length=32
    )

    panels = [
        FieldPanel("subject", read_only=True),
        # FieldPanel("attribute", read_only=True),
        # FieldPanel("focus", read_only=True),
        # FieldPanel("parent", read_only=True),
        # FieldPanel("parent_id", read_only=True),
        # FieldPanel("parent_article_type", read_only=True),
        FieldPanel("message", read_only=True),
        FieldPanel("data", read_only=True),
    ]

    # def __str__(self):
    #     return str(self.row)

    class Meta:
        verbose_name = _("XML validation result")
        verbose_name_plural = _("XML validation results")

        indexes = [
            models.Index(
                fields=[
                    "attribute",
                ]
            ),
            models.Index(
                fields=[
                    "validation_type",
                ]
            ),
            models.Index(
                fields=[
                    "focus",
                ]
            ),
        ]


class XMLInfo(BaseXMLValidationResult):
    report = ParentalKey(
        "XMLInfoReport",
        verbose_name=_("Report"),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="xml_info",
    )

    class Meta:
        verbose_name = _("XML info")
        verbose_name_plural = _("XML infos")

    panels = BaseXMLValidationResult.panels


class XMLError(BaseXMLValidationResult, ClusterableModel):
    report = ParentalKey(
        "XMLErrorReport",
        verbose_name=_("Report"),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="xml_error",
    )
    expected_value = models.JSONField(
        _("Expected value"),
        null=True,
        blank=True,
    )
    got_value = models.JSONField(_("Got value"), null=True, blank=True)
    advice = models.TextField(_("Advice"), null=True, blank=True)
    reaction = models.CharField(
        _("Reaction"),
        max_length=16,
        choices=choices.ERROR_REACTION,
        default=choices.ER_REACTION_FIX,
        null=True,
        blank=True,
    )
    qa_decision = models.CharField(
        _("Decision"),
        max_length=32,
        choices=choices.ERROR_DECISION,
        null=True,
        blank=True,
    )

    panels = [
        FieldPanel("status", read_only=True),
        FieldPanel("advice", read_only=True),
        FieldPanel("got_value", widget=ReadOnlyPrettyJSONWidget()),
        FieldPanel("expected_value", widget=ReadOnlyPrettyJSONWidget()),
        FieldPanel("data", widget=ReadOnlyPrettyJSONWidget()),
        FieldPanel("reaction"),
    ]

    class Meta:
        verbose_name = _("XML error")
        verbose_name_plural = _("XML errors")
        indexes = [
            models.Index(
                fields=[
                    "reaction",
                ]
            ),
            models.Index(
                fields=[
                    "qa_decision",
                ]
            ),
        ]

    @property
    def is_catalog_comparison(self):
        return (
            isinstance(self.data, dict)
            and self.data.get("expected_value_source") == choices.CATALOG_EXPECTED_VALUE_SOURCE
        )

    @classmethod
    def get_numbers(cls, package, report=None):
        # ER_REACTION_FIX = "to-fix"
        # ER_REACTION_NOT_TO_FIX = "not-to-fix"
        # ER_REACTION_IMPOSSIBLE_TO_FIX = "unable-to-fix"

        # FIXME
        params = {}
        if report:
            params["report"] = report
        else:
            params["report__package"] = package

        total = 0
        items = _get_numbers()
        items.update(
            {"total_to-fix": 0, "total_not-to-fix": 0, "total_unable-to-fix": 0}
        )
        for item in (
            cls.objects.filter(**params)
            .values("status", "reaction")
            .annotate(total=Count("id"))
        ):
            status_key = "total_" + (item.get("status") or "").lower()
            if status_key not in items:
                continue
            items[status_key] += item["total"]
            reaction_key = "total_" + (item.get("reaction") or "")
            if reaction_key in items:
                items[reaction_key] += item["total"]
            total += item["total"]

        items["total"] = total
        logging.info(f"XMLError.get_numbers : {items}")

        return items


class BaseValidationReport(CommonControlField):
    REPORT_GROUP_LABELS = {
        "journal-meta": _("Journal metadata"),
        "subject": _("Subjects"),
        "table-wrap": _("Tables"),
        "list": _("Lists"),
        "article-id": _("Document identifiers"),
        "article dates": _("Document dates"),
        "history": _("Editorial dates"),
        "article-type": _("Document type"),
        "contrib": _("Contributors"),
        "aff": _("Affiliations"),
        "author-notes": _("Author notes"),
        "id and rid": _("Identifiers and cross-references"),
        "fig": _("Figures"),
        "disp-formula": _("Display formulas"),
        "inline-formula": _("Inline formulas"),
        "reference": _("References"),
        "accessibility": _("Accessibility"),
        "app": _("Appendices"),
        "ext-link": _("External links"),
        "graphic": _("Images"),
        "sec": _("Sections"),
    }

    REPORT_NAMES = (
        gettext_noop("XML Error Report"),
        gettext_noop("XML Info Report"),
        gettext_noop("Assets Report"),
        gettext_noop("Renditions Report"),
        gettext_noop("Renditions content report"),
        gettext_noop("DTD Report"),
        gettext_noop("Style checker Report"),
        gettext_noop("Web page Report"),
        gettext_noop("Package file"),
        gettext_noop("File Report"),
    )

    title = models.CharField(_("Title"), null=True, blank=True, max_length=128)
    category = models.CharField(
        _("Validation category"),
        max_length=32,
        choices=choices.VALIDATION_CATEGORY,
        null=False,
        blank=False,
    )
    creation = models.CharField(
        _("Report generation"),
        max_length=16,
        choices=choices.REPORT_CREATION,
        default=choices.REPORT_CREATION_NONE,
        null=False,
        blank=False,
    )
    ValidationResultClass = BaseValidationResult
    base_form_class = CoreAdminModelForm

    panels = [
        AutocompletePanel("package", read_only=True),
        ReportTitlePanel("title", read_only=True),
    ]

    def __str__(self):
        return f"{self.package} {self.display_title()}"

    class Meta:
        abstract = True
        verbose_name = _("Validation Report")
        verbose_name_plural = _("Validation Reports")
        unique_together = [
            (
                "package",
                "title",
                "category",
            )
        ]
        indexes = [
            models.Index(
                fields=[
                    "title",
                ]
            ),
            models.Index(
                fields=[
                    "creation",
                ]
            ),
            models.Index(
                fields=[
                    "category",
                ]
            ),
        ]

    @display(description=_("Title"), ordering="title")
    def display_title(self):
        """Traduz o título para exibição sem alterar o valor armazenado."""
        if not self.title:
            return self.title

        name, separator, group = self.title.partition(": ")
        if name not in self.REPORT_NAMES:
            return gettext(self.title)

        translated = gettext(
            "Successful XML checks" if name == "XML Info Report" else name
        )

        return f"{translated}: {group}" if separator else translated

    @property
    def display_heading(self):
        title, separator, group = (self.title or "").partition(": ")

        if title == "XML Error Report" and separator:
            return self.REPORT_GROUP_LABELS.get(group, group)

        return self.display_title()

    @staticmethod
    def validation_state(counts, creation):
        if creation == choices.REPORT_CREATION_WIP:
            return "processing"

        if any(
            counts.get(status)
            for status in (
                choices.VALIDATION_RESULT_BLOCKING,
                choices.VALIDATION_RESULT_CRITICAL,
                choices.VALIDATION_RESULT_FAILURE,
            )
        ):
            return "error"

        if counts.get(choices.VALIDATION_RESULT_WARNING):
            return "warning"

        if any(
            total > 0
            for status, total in counts.items()
            if status
            not in (
                choices.VALIDATION_RESULT_SUCCESS,
                choices.VALIDATION_RESULT_INFO,
            )
        ):
            return "review"

        if counts.get(choices.VALIDATION_RESULT_INFO):
            return "info"

        if creation == choices.REPORT_CREATION_DONE and counts.get(
            choices.VALIDATION_RESULT_SUCCESS
        ):
            return "success"

        return "empty"

    @property
    def validation_summary(self):
        counts = {
            item["status"]: item["total"]
            for item in self.validation_results.order_by()
            .values("status")
            .annotate(total=Count("pk"))
        }

        return {
            "state": self.validation_state(counts, self.creation),
            "success_total": counts.get(choices.VALIDATION_RESULT_SUCCESS, 0),
            "counts": [
                {"status": status.lower(), "label": label, "total": counts[status]}
                for status, label in choices.VALIDATION_RESULT_DISPLAY
                if counts.get(status)
            ],
        }

    @classmethod
    def get(cls, package=None, title=None, category=None):
        return cls.objects.get(package=package, title=title, category=category)

    @classmethod
    def create(cls, user, package=None, title=None, category=None):
        try:
            obj = cls()
            obj.creator = user
            obj.package = package
            obj.title = title
            obj.category = category
            obj.creation = choices.REPORT_CREATION_WIP
            obj.save()
            return obj
        except IntegrityError:
            logging.info({"package": package, "title": title, "category": category})
            return cls.get(package, title, category)

    @classmethod
    def create_or_update(cls, user, package, title, category, reset_validations):
        try:
            obj = cls.get(package, title, category)
            if reset_validations:
                obj.validation_results.all().delete()
            return obj
        except cls.DoesNotExist:
            return cls.create(user, package, title, category)

    def add_validation_result(
        self,
        status=None,
        message=None,
        data=None,
        subject=None,
    ):
        validation_result = self.ValidationResultClass.create(
            subject=subject or data and data.get("subject"),
            status=status,
            message=message,
            data=data,
            creator=self.creator,
        )
        validation_result.report = self
        validation_result.save()
        return validation_result

    @property
    def data(self):
        data = {
            "updated": self.updated and self.updated.isoformat()[:16].replace("T", " "),
            "creation": self.creation,
            "id": self.id,
            "category": self.category,
            "title": self.display_title(),
        }
        data.update(self.get_numbers())
        logging.info(data)
        return data

    def finish_validations(self):
        self.creation = choices.REPORT_CREATION_DONE
        self.save()

    def get_numbers(self):
        items = _get_numbers()
        for item in (
            self.validation_results.all().values("status").annotate(total=Count("id"))
        ):
            items["total_" + item["status"].lower()] = item["total"]
        items["total"] = sum(items.values())
        logging.info(f"BaseValidationReport.get_numbers: {items}")

        return items


class PkgValidationResult(BaseValidationResult):
    report = ParentalKey(
        "ValidationReport",
        verbose_name=_("Report"),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="pkg_validation_result",
    )


class ValidationReport(BaseValidationReport, ClusterableModel):
    package = ParentalKey(
        Package,
        verbose_name=_("Document"),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="validation_report",
    )

    panels = BaseValidationReport.panels + [
        InlinePanel("pkg_validation_result", label=_("Result"))
    ]

    ValidationResultClass = PkgValidationResult

    @property
    def validation_results(self):
        return self.pkg_validation_result


class XMLInfoReport(BaseValidationReport, ClusterableModel):
    package = ParentalKey(
        Package,
        verbose_name=_("Document"),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="xml_info_report",
    )
    file = models.FileField(
        _("Report File"), upload_to=upload_package_directory_path, null=True, blank=True
    )
    panels = BaseValidationReport.panels + [ReportFilePanel("file", read_only=True)]

    ValidationResultClass = XMLInfo

    @property
    def validation_results(self):
        return self.xml_info

    def save_file(self, filename, content):
        try:
            self.file.delete(save=True)
        except Exception:
            pass
        self.file.save(filename, ContentFile(content))

    def generate_report(self):
        item = self.validation_results.first()

        if not item:
            return

        fieldnames = ["package"]
        fieldnames.extend(XMLInfo.cols)

        filename = self.package.name + f"-{report_datetime()}-xml_info.csv"
        with TemporaryDirectory() as targetdir:
            target = os.path.join(targetdir, filename)

            with open(target, "w", newline="") as csvfile:
                writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
                writer.writeheader()

                for row in self.ValidationResultClass.rows(self.package, fieldnames):
                    writer.writerow(row)

            # saved optimised
            with open(target, "rb") as fp:
                self.save_file(filename, fp.read())

    def finish_validations(self):
        self.generate_report()
        self.creation = choices.REPORT_CREATION_DONE
        self.save()


class XMLErrorReport(BaseValidationReport, ClusterableModel):
    package = ParentalKey(
        Package,
        verbose_name=_("Document"),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="xml_error_report",
    )
    xml_producer_ack = models.BooleanField(
        _("I have reviewed all findings in this report"),
        blank=True,
        null=True,
        default=False,
    )

    panels = (
        []
        + BaseValidationReport.panels
        + [
            # FieldPanel("package"),
            InlinePanel("xml_error", label=_("XML error")),
            FieldPanel("xml_producer_ack"),
        ]
    )

    base_form_class = XMLErrorReportForm
    ValidationResultClass = XMLError

    @property
    def review_is_waived(self):
        return bool(
            self.creation == choices.REPORT_CREATION_DONE
            and not self.xml_producer_ack
            and self.package_id
            and self.package.xml_review_is_closed
        )

    def is_review_read_only_for(self, user):
        if not self.package_id or self.package.xml_review_is_closed:
            return True
        if XMLError.objects.filter(
            report__package_id=self.package_id, status=choices.VALIDATION_RESULT_CRITICAL
        ).exists():
            return True

        return not (
            user.has_perm("upload.change_xmlerrorreport")
            and (
                user.is_superuser
                or user.pk in (self.package.creator_id, self.package.assignee_id)
            )
        )

    @transaction.atomic
    def save_responses(self, responses, user, complete_review=False):
        # Lock the package before the report, as when submitting the responses.
        package = Package.objects.select_for_update().filter(pk=self.package_id).first()
        report = (
            type(self).objects.select_for_update()
            .filter(
                pk=self.pk,
                package_id=self.package_id,
                creation=choices.REPORT_CREATION_DONE,
            )
            .first()
        )
        if package is None or report is None:
            raise ValidationError(
                _("The report has changed. Reload it before saving your responses."),
                code="report_changed",
            )

        report.package = package
        if report.is_review_read_only_for(user):
            raise PermissionDenied

        results = list(
            flow_checks.reviewable_xml_findings(report.validation_results)
            .select_for_update()
            .filter(pk__in=responses)
        )
        if {result.pk for result in results} != set(responses):
            raise ValidationError(
                _("The report has changed. Reload it before saving your responses."),
                code="report_changed",
            )

        if any(
            reaction not in dict(choices.ERROR_REACTION)
            for reaction in responses.values()
        ):
            raise ValidationError(_("Select a valid response."), code="invalid_choice")

        now = timezone.now()
        for result in results:
            report.validation_results.filter(pk=result.pk).update(
                reaction=responses[result.pk], updated_by=user, updated=now
            )

        report.updated_by = user
        report.updated = now
        update_fields = ["updated_by", "updated"]
        if complete_review:
            report.xml_producer_ack = True
            update_fields.append("xml_producer_ack")
        report.save(update_fields=update_fields)
        package.calculate_validation_numbers()

    class Meta:
        verbose_name = _("XML Error Report")
        verbose_name_plural = _("XML Error Reports")
        indexes = [
            models.Index(
                fields=[
                    "xml_producer_ack",
                ]
            ),
        ]

    @property
    def validation_results(self):
        return self.xml_error

    @property
    def data(self):
        d = super().data
        d["xml_producer_ack"] = self.xml_producer_ack
        d.update(self.get_numbers())
        return d

    def get_numbers(self):

        numbers = super().get_numbers()

        items = {}
        for item in (
            self.validation_results.all().values("reaction").annotate(total=Count("id"))
        ):
            items[item["reaction"]] = item["total"]
        # TODO
        # for item in self.validation_results.all().values("status", "reaction").annotate(total=Count("id")):
        #     items[(item["status"], item["reaction"])] = item["total"]

        numbers.update(
            {
                "reaction_to_fix": items.get(choices.ER_REACTION_FIX) or 0,
                "reaction_impossible_to_fix": items.get(
                    choices.ER_REACTION_IMPOSSIBLE_TO_FIX
                )
                or 0,
                "reaction_not_to_fix": items.get(choices.ER_REACTION_NOT_TO_FIX) or 0,
            }
        )
        logging.info(f"XMLErrorReport.get_numbers: {numbers}")

        return numbers


@register_setting
class UploadSetting(BaseGenericSetting):
    multicollection_release = models.CharField(
        verbose_name=_("Release of articles in more than one collection"),
        max_length=16,
        choices=choices.MULTICOLLECTION_RELEASE,
        default=choices.RELEASE_BY_COLLECTION,
        help_text=_(
            "Automatic publication on the public website of an article in "
            "more than one collection: in each collection whose rules allow "
            "it, or only when the rules of all the collections allow it. In "
            "both cases, the manual approval can publish the article, as an "
            "exception, in the collections whose rules accept the package."
        ),
    )

    panels = [
        FieldPanel("multicollection_release"),
    ]

    class Meta:
        verbose_name = _("Upload settings")

    @classmethod
    def get_multicollection_release(cls):
        return cls.load().multicollection_release or choices.RELEASE_BY_COLLECTION


class UploadValidator(CommonControlField):
    collection = models.ForeignKey(
        Collection,
        verbose_name=_("Collection"),
        null=True,
        blank=False,
        on_delete=models.SET_NULL,
    )
    max_xml_warnings_percentage = models.DecimalField(
        verbose_name=_("Maximum XML warnings (%)"),
        max_digits=5,
        decimal_places=2,
        default=100.00,
        help_text=_("0 to 100"),
    )
    max_xml_errors_percentage = models.DecimalField(
        verbose_name=_("Maximum XML errors (%)"),
        max_digits=5,
        decimal_places=2,
        default=50.00,
        help_text=_("0 to 100"),
    )
    max_impossible_to_fix_percentage = models.DecimalField(
        verbose_name=_("Maximum impossible-to-fix errors (%)"),
        max_digits=5,
        decimal_places=2,
        default=50.00,
        help_text=_("0 to 100"),
    )
    decision_for_critical_errors = models.CharField(
        verbose_name=_("Decision for critical errors"),
        max_length=32,
        null=True,
        blank=True,
        choices=choices.CRITICAL_ERROR_DECISION,
        default=choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS,
    )
    publication_rule = models.CharField(
        verbose_name=_("Publication policy"),
        max_length=16,
        null=True,
        blank=True,
        choices=choices.PUBLICATION_RULE,
        default=choices.FLEXIBLE_AUTO_PUBLICATION,
    )
    validation_params = models.JSONField(
        verbose_name=_("Validation parameters"), null=True, blank=True
    )

    panels = [
        FieldPanel("collection"),
        FieldPanel("max_xml_warnings_percentage"),
        FieldPanel("max_xml_errors_percentage"),
        FieldPanel("max_impossible_to_fix_percentage"),
        FieldPanel("decision_for_critical_errors"),
        FieldPanel("publication_rule"),
        FieldPanel("validation_params", widget=ReadOnlyPrettyJSONWidget()),
    ]
    base_form_class = UploadValidatorForm

    def __str__(self):
        return (
            str(self.collection) if self.collection_id else str(_("Validation rules"))
        )

    class Meta:
        verbose_name = _("Validation rules")
        verbose_name_plural = _("Validation rules")
        constraints = [
            models.UniqueConstraint(
                fields=["collection"], name="upload_rule_unique_collection"
            ),
        ]

    @classmethod
    def get(cls, collection=None):
        if collection is not None:
            try:
                return cls.objects.get(collection=collection)
            except cls.DoesNotExist:
                pass

        return cls(collection=collection, publication_rule=choices.MANUAL_PUBLICATION)

    def check_xml_errors_percentage(self, value):
        return self.validate_number(value, self.max_xml_errors_percentage)

    def check_xml_warnings_percentage(self, value):
        return self.validate_number(value, self.max_xml_warnings_percentage)

    def check_impossible_to_fix_percentage(self, value):
        return self.validate_number(value, self.max_impossible_to_fix_percentage)

    def validate_number(self, value, max_value):
        if not value:
            return True
        if flow_checks.is_strict_publication_rule(self.publication_rule):
            return False
        return value <= max_value

    def is_acceptable_package(self, package):
        """Avalia os limites aplicáveis à conclusão da revisão do pacote."""
        if not package.is_validation_finished:
            return False
        if package.blocking_errors:
            return False

        review_finished = package.is_error_review_finished
        logging.info(
            f"UploadValidator.is_acceptable_package - review finished: {review_finished}"
        )
        if review_finished:
            # avalia os números de erros, deduzindo os falsos positivos
            if not self.check_impossible_to_fix_percentage(
                package.declared_impossible_to_fix_percentage
            ):
                return False
            if not self.check_xml_errors_percentage(package.xml_errors_percentage):
                return False
            return True

        if not self.check_xml_errors_percentage(package.xml_errors_percentage):
            return False
        if not self.check_xml_warnings_percentage(package.xml_warnings_percentage):
            return False

        return True

    def can_publish_automatically(self, package):
        if package.critical_errors:
            return False
        if not flow_checks.is_automatic_publication_rule(self.publication_rule):
            return False
        if not flow_checks.has_validation_results(
            package
        ) or not self.is_acceptable_package(package):
            return False

        if flow_checks.is_strict_publication_rule(self.publication_rule):
            return not package.has_errors

        return self.check_xml_warnings_percentage(package.xml_warnings_percentage)

    def allows_manual_publication(
        self, package, *, allow_exceptional_publication=False
    ):
        """
        A publicação normal segue a regra de validação da coleção.
        A excepcional exige uma validação concluída com resultados.
        """
        if not package.is_validation_finished:
            return False
        if not flow_checks.has_validation_results(package):
            return False
        if allow_exceptional_publication:
            return True
        if flow_checks.requires_correction(self.get_pos_validation_status(package)):
            return False
        return self.is_acceptable_package(package)

    def get_pos_validation_status(self, package, blocking_error_status=None):
        if not flow_checks.has_validation_results(package):
            return choices.PACKAGE_STATUS_ENQUEUED_FOR_VALIDATION

        if flow_checks.has_blocking_errors(package):
            return blocking_error_status or choices.PACKAGE_STATUS_PENDING_CORRECTION

        if not package.has_errors:
            return choices.PACKAGE_STATUS_READY_TO_PREVIEW

        if flow_checks.is_strict_publication_rule(self.publication_rule):
            return choices.PACKAGE_STATUS_PENDING_CORRECTION

        if package.critical_errors:
            return self.decision_for_critical_errors

        return choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS


class CollectionsUploadValidator:
    """
    Regras de validação / aceitação do pacote em cada uma das suas coleções
    (um UploadValidator por coleção; coleção sem regra usa a publicação
    manual).

    O pacote tem um único status: o mais favorável entre as coleções, para
    que a coleção que exige correção não impeça as demais. A publicação
    aprovada manualmente é decidida por coleção (somente nas coleções que
    aceitam o pacote).

    A publicação automática no site público depende da liberação
    configurada (UploadSetting.multicollection_release): em cada coleção
    cujas regras a permitem ou, se exigida a aprovação de todas as
    coleções, somente quando as regras de todas a permitem. Sem a
    publicação automática, a aprovação manual pode publicar o pacote, como
    exceção, nas coleções que o aceitam.
    """

    def __init__(self, validators, release=None):
        self.validators = list(validators)
        self.release = release or choices.RELEASE_BY_COLLECTION

    @classmethod
    def for_collections(cls, collections):
        validators = [UploadValidator.get(collection=item) for item in collections]
        release = None
        if len(validators) > 1:
            release = UploadSetting.get_multicollection_release()
        return cls(validators or [UploadValidator.get()], release=release)

    @property
    def has_many_collections(self):
        return len(self.validators) > 1

    @property
    def collections(self):
        return [item.collection for item in self.validators if item.collection]

    @property
    def validation_params(self):
        """
        Parâmetros de validação do conteúdo do XML: os de todas as coleções;
        para o mesmo parâmetro, prevalece o da 1ª coleção (ordem do acrônimo)
        """
        params = {}
        for validator in self.validators:
            for name, value in (validator.validation_params or {}).items():
                params.setdefault(name, value)
        return params

    def get_pos_validation_status(self, package, blocking_error_status=None):
        return flow_checks.most_favorable_status(
            validator.get_pos_validation_status(
                package, blocking_error_status=blocking_error_status
            )
            for validator in self.validators
        )

    def is_acceptable_package(self, package):
        return any(
            validator.is_acceptable_package(package) for validator in self.validators
        )

    def can_publish_automatically(self, package):
        return bool(self.get_automatic_publication_collections(package))

    def get_automatic_publication_collections(self, package):
        """
        Coleções cujas regras permitem a publicação automática do pacote;
        nenhuma se a liberação exige a aprovação de todas as coleções e a
        regra de alguma delas não a permite
        """
        collections = [
            validator.collection
            for validator in self.validators
            if validator.collection and validator.can_publish_automatically(package)
        ]
        if (
            self.has_many_collections
            and flow_checks.requires_approval_of_all_collections(self.release)
            and len(collections) < len(self.validators)
        ):
            return []
        return collections

    def get_manual_publication_collections(
        self, package, *, allow_exceptional_publication=False, approved_acronyms=None
    ):
        """Na retentativa, reavalia somente as coleções da aprovação registrada."""
        allow_exceptional_publication = (
            allow_exceptional_publication or approved_acronyms is not None
        )
        return [
            validator.collection
            for validator in self.validators
            if validator.collection
            and (
                approved_acronyms is None
                or validator.collection.acron in approved_acronyms
            )
            and validator.allows_manual_publication(
                package, allow_exceptional_publication=allow_exceptional_publication
            )
        ]

    def get_decisions(self, package, blocking_error_status=None):
        """Decisão de cada coleção, conforme as suas regras"""
        return {
            (validator.collection and validator.collection.acron) or "": {
                "rule_id": validator.pk,
                "publication_rule": validator.publication_rule,
                "status": validator.get_pos_validation_status(
                    package, blocking_error_status=blocking_error_status
                ),
                "acceptable": validator.is_acceptable_package(package),
                "automatic_publication": validator.can_publish_automatically(package),
                "manual_publication": validator.allows_manual_publication(package),
            }
            for validator in self.validators
        }


class ArchivedPackage(Package):

    class Meta:
        proxy = True
        verbose_name = _("Archived document")
        verbose_name_plural = _("Archived documents")


class PackageInCollection:
    """
    Pacote do Upload (Package) em uma das suas coleções.

    O usuário deposita o pacote uma única vez; o XML é multiplicado, um por
    coleção, como na migração (ArticleProc): cada XML recebe a coleção
    (xml_with_pre.collection), o acrônimo do periódico na coleção
    (JournalProc.acron) e o pid v2 com o PID do fascículo na coleção
    (IssueProc.pid) e gera o SPSPkg e o Article da coleção.

    Não é um modelo: o SPSPkg da coleção é identificado por
    collection_pid_v2. Fornece a interface de "article_proc" esperada por
    SPSPkg.create_or_update, pelo requester do pid provider e pela
    publicação (start, pk, collection, issue_proc, sps_pkg, article).
    """

    def __init__(self, package, issue_proc):
        self.package = package
        self.issue_proc = issue_proc
        self.collection = issue_proc.collection
        self.journal_proc = issue_proc.journal_proc
        self.sps_pkg = self._get_sps_pkg()
        self.article = self._get_article()

    def __str__(self):
        return f"{self.package} ({self.collection_acron})"

    @property
    def pk(self):
        return self.package.pk

    @property
    def collection_id(self):
        return self.collection and self.collection.id

    @property
    def collection_acron(self):
        return self.collection and self.collection.acron

    @property
    def journal(self):
        return self.package.journal

    @property
    def issue(self):
        return self.package.issue

    def start(self, user, name):
        return self.package.start(user, f"{name} ({self.collection_acron})")

    def _is_of_this_collection(self, item):
        return bool(
            item
            and item.collection_pid_v2_id
            and item.collection_pid_v2.collection_id == self.collection.id
        )

    def _get_sps_pkg(self):
        """
        SPSPkg da coleção: vinculado à coleção (collection_pid_v2) ou,
        pacote anterior à multiplicação por coleção, o SPSPkg do Package
        ainda não vinculado a nenhuma coleção
        """
        if not self.package.sps_pkg_id:
            return None
        # consulta o banco: o SPSPkg do Package pode ter sido vinculado a
        # outra coleção nesta mesma execução
        sps_pkg = SPSPkg.objects.filter(pk=self.package.sps_pkg_id).first()
        if not sps_pkg:
            return None
        if self._is_of_this_collection(sps_pkg):
            return sps_pkg
        if sps_pkg.ppx_id:
            try:
                return SPSPkg.search_by_ppx_id(sps_pkg.ppx_id, self.collection)
            except SPSPkg.DoesNotExist:
                pass
        if not sps_pkg.collection_pid_v2_id:
            return sps_pkg
        return None

    def _get_article(self):
        if self.sps_pkg:
            article = Article.objects.filter(sps_pkg=self.sps_pkg).first()
            if article:
                return article
        article = self.package.article
        if article and (
            not article.collection_pid_v2_id or self._is_of_this_collection(article)
        ):
            # artigo anterior à multiplicação por coleção
            return article
        return None

    @property
    def is_linked_to_collection(self):
        return self._is_of_this_collection(self.sps_pkg)

    def complete_xml(self, user, xml_with_pre):
        """
        Completa o XML da coleção: coleção, acrônimo do periódico na coleção
        e pid v2 com o PID do fascículo na coleção
        """
        # identifica a coleção de origem do XML (custom-meta)
        if xml_with_pre.collection != self.collection_acron:
            xml_with_pre.collection = self.collection_acron

        # o acrônimo do periódico depende da coleção (JournalProc.acron)
        journal_acron = self.journal_proc and self.journal_proc.acron
        if journal_acron and journal_acron != xml_with_pre.journal_acron:
            xml_with_pre.journal_acron = journal_acron

        # pid v2 do documento na coleção: "S" + PID do fascículo na coleção
        issue_pid = self.issue_proc.pid
        article_pid_v2 = (
            self.is_linked_to_collection and self.article and self.article.pid_v2
        )
        if flow_checks.is_pid_v2_of_issue(article_pid_v2, issue_pid):
            pid_v2 = article_pid_v2
        elif flow_checks.is_pid_v2_of_issue(xml_with_pre.v2, issue_pid):
            pid_v2 = xml_with_pre.v2
        else:
            pid_v2_gen = PidV2Generator(xml_with_pre)
            pid_v2 = pid_v2_gen.generate(
                user, self.journal, self.issue, issue_pid=issue_pid
            )
        if xml_with_pre.v2 != pid_v2:
            xml_with_pre.v2 = pid_v2

    def requires_sps_pkg_update(self, xml_file_changed, force_update):
        return flow_checks.requires_sps_pkg_update(
            xml_file_changed,
            force_update,
            self.is_linked_to_collection,
            self.sps_pkg,
        )

    def prepare_sps_package(self, user, xml_file_changed=None, force_update=None):
        """
        Cria / atualiza o SPSPkg e o Article da coleção a partir de uma
        cópia do pacote depositado com o XML da coleção
        """
        if self.requires_sps_pkg_update(xml_file_changed, force_update):
            with TemporaryDirectory() as targetdir:
                zip_path = os.path.join(
                    targetdir, os.path.basename(self.package.file.path)
                )
                copyfile(self.package.file.path, zip_path)
                xml_with_pre = None
                for xml_with_pre in XMLWithPre.create(path=zip_path):
                    break
                if not xml_with_pre:
                    raise ValueError(f"Unable to read the XML of {self}")

                self.complete_xml(user, xml_with_pre)
                update_zip_file(zip_path, xml_with_pre.filename, xml_with_pre)

                texts = {
                    "xml_langs": list(xml_with_pre.langs),
                    "pdf_langs": [
                        rendition["lang"] for rendition in xml_with_pre.renditions
                    ],
                }
                sps_pkg = SPSPkg.create_or_update(
                    user,
                    sps_pkg_zip_path=zip_path,
                    origin=package_choices.PKG_ORIGIN_UPLOAD,
                    is_public=bool(self.article and self.article.is_public),
                    original_pkg_components=xml_with_pre.components,
                    texts=texts,
                    article_proc=self,
                )
            if not sps_pkg:
                raise ValueError(f"Unable to create the SPS package of {self}")
            if not self._is_of_this_collection(sps_pkg):
                raise ValueError(
                    f"SPS package {sps_pkg} of {self} is not linked to the collection"
                )
            self.sps_pkg = sps_pkg
            self.article = None

        if flow_checks.requires_article_update(self.article, self.sps_pkg):
            self.article = Article.create_or_update(
                user,
                self.sps_pkg,
                self.issue,
                self.journal,
                self.package.order,
                collection=self.collection,
            )
        return self


class PidReservation(models.Model):
    pkg_name = models.CharField(
        _("Package name"), max_length=100, null=True, blank=True
    )
    pid_v2 = models.CharField(_("PID v2"), max_length=24, null=True, blank=True)

    class Meta:
        verbose_name = _("Pid Reservation")
        verbose_name_plural = _("Pid Reservations")
        indexes = [
            models.Index(
                fields=[
                    "pkg_name",
                ]
            ),
            models.Index(
                fields=[
                    "pid_v2",
                ]
            ),
        ]

    @classmethod
    def get(cls, pid_v2=None, pkg_name=None, name_list=None):
        params = {}
        if pid_v2:
            params["pid_v2"] = pid_v2
        if pkg_name:
            params["pkg_name"] = pkg_name
        if name_list:
            params["pkg_name__in"] = name_list
        if not params:
            raise ValueError("PidReservation.is_reserved requires params")

        return cls.objects.get(**params)

    @classmethod
    def create(cls, pid_v2=None, pkg_name=None):
        try:
            obj = cls()
            obj.pid_v2 = pid_v2
            obj.pkg_name = pkg_name
            obj.save()
            return obj
        except IntegrityError:
            return cls.get(pid_v2, pkg_name)

    @classmethod
    def create_or_update(cls, pid_v2=None, pkg_name=None):
        try:
            return cls.get(pid_v2, pkg_name)
        except cls.DoesNotExist:
            return cls.create(pid_v2, pkg_name)


class PidV2Generator:
    def __init__(self, xml_with_pre):
        self.xml_with_pre = xml_with_pre
        self.issue_pid = None
        self.log = None

    def generate(self, user, journal, issue, issue_pid=None):
        """
        pid v2 do documento: "S" + PID do fascículo + sufixo

        issue_pid: PID do fascículo na coleção do XML (xml_with_pre.collection);
            pid v2 registrado ou reservado de outro fascículo (ex.: de outra
            coleção, cujo PID do fascículo é outro) não é reaproveitado
        """
        self.log = []
        self.issue_pid = issue_pid
        registered = PidProviderXML.is_registered(self.xml_with_pre)
        if registered and self.is_issue_pid_v2(registered.get("v2")):
            self.log.append(_("Setting package.pid_v2 from PidProviderXML"))
            return registered.get("v2")

        try:
            name_list = self.xml_with_pre.pkg_name_variations
        except AttributeError:
            name_list = [self.xml_with_pre.sps_pkg_name]
            name_list.extend(self.xml_with_pre.deprecated_sps_pkg_name_list)
        # o mesmo pacote pode ter uma reserva por coleção (PID do fascículo)
        for pid_v2 in PidReservation.objects.filter(
            pkg_name__in=name_list
        ).values_list("pid_v2", flat=True):
            if self.is_issue_pid_v2(pid_v2):
                return pid_v2

        self.issue_pid = issue_pid or self.get_issue_pid(user, journal, issue)
        if not self.issue_pid:
            self.log.append(
                _(
                    "Unable to set package.pid_v2 because issue ({}) is not registered"
                ).format(issue)
            )
            raise ValueError("Package.generate_pid_v2: Missing issue_pid")

        pid_v2 = self.generate_pid_v2_from_metadata()
        # if not pid_v2:
        #     logging.info("PidV2Generator.generate get_random_pid_v2")
        #     pid_v2 = self.get_random_pid_v2()

        if not pid_v2:
            raise ValueError(
                f"Unable to get pid v2 for {self.xml_with_pre.sps_pkg_name}"
            )

        self.reserve_pid_v2(pid_v2)
        if registered:
            self.update_pid_provider_v2(registered.get("v3"), pid_v2)

        return pid_v2

    def is_issue_pid_v2(self, pid_v2):
        """pid v2 pertence ao fascículo (issue_pid), se informado"""
        if not pid_v2:
            return False
        if not self.issue_pid:
            return True
        return flow_checks.is_pid_v2_of_issue(pid_v2, self.issue_pid)

    def reserve_pid_v2(self, pid_v2):
        try:
            PidReservation.create(
                pid_v2=pid_v2, pkg_name=self.xml_with_pre.sps_pkg_name
            )
        except Exception:
            self.log.append(
                _("Unable to reserve pid_v2 {} for {}").format(
                    pid_v2, self.xml_with_pre.sps_pkg_name
                )
            )

    def update_pid_provider_v2(self, pid_v3, pid_v2):
        try:
            PidProviderXML.objects.filter(v3=pid_v3).update(v2=pid_v2)
        except Exception:
            self.log.append(
                _("Unable to update pid_provider ({}) with {}").format(pid_v3, pid_v2)
            )

    @staticmethod
    def string_to_5_digits(input_string):
        return (zlib.crc32(input_string.encode()) & 0xFFFFFFFF) % 100000

    def generate_pid_v2_from_source(self, source):
        logging.info(f"PidV2Generator.generate generate_pid_v2_from_source {source}")
        if not source:
            return None

        suffix = PidV2Generator.string_to_5_digits(source)
        pid_v2 = (
            f"S{self.issue_pid}{suffix:05d}"  # Garante 5 dígitos com zeros à esquerda
        )
        logging.info(
            f"PidV2Generator.generate generate_pid_v2_from_source pid_v2: {pid_v2}"
        )

        if PidV2Generator.is_free(pid_v2):

            logging.info(
                f"PidV2Generator.generate generate_pid_v2_from_source VALID: {pid_v2}"
            )
            return pid_v2

        return None

    def generate_pid_v2_from_metadata(self):
        sources = (
            ("fpage", self.xml_with_pre.fpage),
            ("elocation_id", self.xml_with_pre.elocation_id),
            ("main_doi", self.xml_with_pre.main_doi),
            ("finger_print", self.xml_with_pre.finger_print),
        )

        for name, source in sources:
            if not source:
                continue
            pid_v2 = self.generate_pid_v2_from_source(source)
            if pid_v2:
                self.log.append(_("Setting v2 ({}) from {}").format(pid_v2, name))
                return pid_v2
        return None

    def get_random_pid_v2(self):
        total = 100000
        values = PidProviderXML.objects.filter(
            v2__startswith=self.issue_pid
        ).values_list("v2", flat=True)
        excluded = set(values)

        values = PidReservation.objects.filter(
            pid_v2__startswith=self.issue_pid
        ).values_list("pid_v2", flat=True)
        excluded.update(values)

        logging.info(f"PidV2Generator.get_random_pid_v2 excluded: {excluded}")

        max_items = total - len(excluded)
        for item in range(max_items):
            logging.info(f"PidV2Generator.get_random_pid_v2 {item}/{max_items}")
            suffix = randint(1, 99999)
            pid_v2 = f"S{self.issue_pid}{suffix:05d}"
            while pid_v2 in excluded:
                suffix = randint(1, 99999)
                pid_v2 = f"S{self.issue_pid}{suffix:05d}"

            excluded.add(pid_v2)
            logging.info(f"PidV2Generator.get_random_pid_v2 {pid_v2}")
            if PidV2Generator.is_free(pid_v2):
                self.log.append(
                    _("Setting v2 ({}) from random {}").format(pid_v2, item)
                )
                return pid_v2

    @staticmethod
    def is_free(pid_v2):
        logging.info("PidV2Generator.is_free?")
        if PidProviderXML._is_registered_pid(v2=pid_v2):
            logging.info("PidV2Generator.is_free False PidProviderXML ")
            return False
        try:
            PidReservation.get(pid_v2=pid_v2)
            logging.info("PidV2Generator.is_free False PidReservation ")
        except PidReservation.DoesNotExist:
            logging.info("PidV2Generator.is_free True PidReservation.DoesNotExist ")
            return True
        except Exception as exc:
            logging.exception(exc)
        return False

    def get_issue_pid(self, user, journal, issue):
        if not issue:
            data_checker = IssueDataChecker(
                journal=journal,
                publication_year=self.xml_with_pre.pub_year,
                volume=self.xml_with_pre.volume,
                suppl=self.xml_with_pre.suppl,
                number=self.xml_with_pre.number,
                user=user,
            )
            issue = data_checker.ensure_proc_exists(force_update=True)
        return IssueProc.get_issue_pid(issue)
