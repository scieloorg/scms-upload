"""
Tasks de ``proc.tasks`` que podem ser disparadas pela interface web do
admin (ver ``tracker.launcher``).

São as "tarefas pais": as que ficam no topo da árvore descrita no
cabeçalho de ``proc/tasks.py`` e só selecionam os itens e agendam as
tarefas filhas.

O teste ``proc/tests/test_task_launcher.py`` compara o registro com a
assinatura real de cada task, para que uma mudança na task não passe
despercebida.
"""

from django.utils.translation import gettext_lazy as _

from tracker import choices as tracker_choices
from tracker.launcher import Field, LaunchableTask, Section, register
from tracker.launcher.fields import BOOL, CHOICE, INT, LIST, MULTIPLE_CHOICE, TEXT, YEAR


def status_choices():
    labels = dict(tracker_choices.PROGRESS_STATUS)
    return [(s, labels.get(s, s)) for s in tracker_choices.VALID_STATUS]


def collection_choices():
    from collection.models import Collection

    return [
        (acron, f"{acron} - {name or ''}")
        for acron, name in Collection.objects.order_by("acron").values_list(
            "acron", "name"
        )
        if acron
    ]


FIELDS = {
    # escopo
    "collection_acron": Field(
        CHOICE,
        _("Collection"),
        _("Empty = all collections"),
        choices=collection_choices,
        empty_label=_("All collections"),
    ),
    "collection_acron_list": Field(
        MULTIPLE_CHOICE,
        _("Collections"),
        _("None selected = all collections"),
        choices=collection_choices,
    ),
    "journal_acron": Field(TEXT, _("Journal acronym"), _("Empty = all journals")),
    "journal_acron_list": Field(
        LIST, _("Journal acronyms"), _("Comma separated. Empty = all journals")
    ),
    "publication_year": Field(YEAR, _("Publication year"), _("YYYY")),
    "issue_folder": Field(TEXT, _("Issue folder"), _("Example: v10n2"), max_length=23),
    "issn_print": Field(TEXT, _("Print ISSN"), max_length=9),
    "issn_electronic": Field(TEXT, _("Electronic ISSN"), max_length=9),
    "article_pid_v3": Field(TEXT, _("Article PID v3"), max_length=23),
    "status": Field(
        MULTIPLE_CHOICE,
        _("Status of the items to process"),
        _(
            "None selected = “To reprocess” and “To do” "
            "(or all except “Doing” when “Force update” is checked)"
        ),
        choices=status_choices,
    ),
    # opções
    "force_update": Field(BOOL, _("Force update"), _("Also reprocess items already done")),
    "force_import_acron_id_file": Field(BOOL, _("Force import of the acron.id file")),
    "force_core_sync": Field(BOOL, _("Force synchronization with Core")),
    "force_migrate_document_records": Field(
        BOOL, _("Force migration of document records")
    ),
    "force_migrate_document_files": Field(BOOL, _("Force migration of document files")),
    "verify": Field(BOOL, _("Verify the SSL certificate of the website API")),
    "timeout": Field(INT, _("Timeout (seconds)"), _("HTTP timeout of each check")),
    # limpeza
    "delete_article_which_is_duplicated": Field(
        BOOL, _("Delete duplicated articles (keeps one)"), destructive=True
    ),
    "delete_article_which_sps_pkg_is_missing": Field(
        BOOL, _("Delete articles without SPS package"), destructive=True
    ),
    "delete_sps_pkg_which_is_duplicated": Field(
        BOOL, _("Delete duplicated SPS packages"), destructive=True
    ),
    "delete_sps_pkg_which_ppx_is_missing": Field(
        BOOL, _("Delete SPS packages without PPX"), destructive=True
    ),
    "delete_article_procs_which_sps_pkg_is_missing": Field(
        BOOL, _("Delete article processes without SPS package"), destructive=True
    ),
    "delete_article_procs_which_is_duplicated": Field(
        BOOL, _("Delete duplicated article processes"), destructive=True
    ),
    # relatório
    "generate_problem_report": Field(
        BOOL, _("Generate the problem report at the end"), initial=True
    ),
    "problem_report_max_items": Field(
        INT,
        _("Maximum number of items in the problem report"),
        _("Empty = default value"),
    ),
}

SECTION_SCOPE = _("Scope")
SECTION_OPTIONS = _("Options")

CLEANUP_SECTION = Section(
    _("Cleanup (deletes records)"),
    (
        "delete_article_which_is_duplicated",
        "delete_article_which_sps_pkg_is_missing",
        "delete_sps_pkg_which_is_duplicated",
        "delete_sps_pkg_which_ppx_is_missing",
        "delete_article_procs_which_sps_pkg_is_missing",
        "delete_article_procs_which_is_duplicated",
    ),
    warning=_(
        "These options permanently delete records before the migration. "
        "Use them only when you know which records are invalid."
    ),
)
REPORT_SECTION = Section(
    _("Problem report"), ("generate_problem_report", "problem_report_max_items")
)

GROUP_JOURNALS = _("Journals")
GROUP_ISSUES = _("Issues")
GROUP_ARTICLES = _("Articles")
GROUP_CHECKS = _("Checks")

VALID_STATUS_HIDDEN = "No effect: only a reminder of the accepted status"

PARENT_TASKS = (
    LaunchableTask(
        key="migrate_and_publish_journals",
        fields=FIELDS,
        task_path="proc.tasks.task_migrate_and_publish_journals",
        group=GROUP_JOURNALS,
        label=_("Migrate and publish journals"),
        description=_(
            "Migrates the journals from the classic website and publishes "
            "them on QA and production."
        ),
        children=(
            "task_migrate_and_publish_journals_by_collection",
            "task_migrate_and_publish_journal",
        ),
        sections=(
            Section(SECTION_SCOPE, ("collection_acron", "journal_acron", "status")),
            Section(
                SECTION_OPTIONS,
                ("force_update", "force_import_acron_id_file", "force_core_sync"),
            ),
            REPORT_SECTION,
        ),
        tracker_names=("proc.tasks.task_migrate_and_publish_journals_by_collection",),
        hidden_params={"valid_status": VALID_STATUS_HIDDEN},
    ),
    LaunchableTask(
        key="publish_journals",
        fields=FIELDS,
        task_path="proc.tasks.task_publish_journals",
        group=GROUP_JOURNALS,
        label=_("Publish journals"),
        description=_("Publishes the journals already migrated (no migration)."),
        children=("task_publish_journal",),
        sections=(
            Section(SECTION_SCOPE, ("collection_acron", "journal_acron")),
            Section(SECTION_OPTIONS, ("force_update", "verify")),
        ),
        tracker_names=("proc.tasks.task_publish_journals",),
    ),
    LaunchableTask(
        key="migrate_and_publish_issues",
        fields=FIELDS,
        task_path="proc.tasks.task_migrate_and_publish_issues",
        group=GROUP_ISSUES,
        label=_("Migrate and publish issues"),
        description=_(
            "Migrates the issues from the classic website and publishes "
            "them on QA and production."
        ),
        children=(
            "task_migrate_and_publish_issues_by_collection",
            "task_migrate_and_publish_issue",
            "task_publish_issue",
        ),
        sections=(
            Section(
                SECTION_SCOPE,
                (
                    "collection_acron",
                    "journal_acron",
                    "publication_year",
                    "issue_folder",
                    "status",
                ),
            ),
            Section(
                SECTION_OPTIONS,
                ("force_update", "force_migrate_document_records"),
            ),
            REPORT_SECTION,
        ),
        tracker_names=("proc.tasks.task_migrate_and_publish_issues_by_collection",),
        hidden_params={"valid_status": VALID_STATUS_HIDDEN},
    ),
    LaunchableTask(
        key="publish_issues",
        fields=FIELDS,
        task_path="proc.tasks.task_publish_issues",
        group=GROUP_ISSUES,
        label=_("Publish issues"),
        description=_("Publishes the issues already migrated (no migration)."),
        children=("task_publish_issue",),
        sections=(
            Section(
                SECTION_SCOPE,
                ("collection_acron", "journal_acron", "publication_year", "issue_folder"),
            ),
            Section(SECTION_OPTIONS, ("force_update", "verify")),
        ),
        tracker_names=("proc.tasks.task_publish_issues",),
    ),
    LaunchableTask(
        key="migrate_and_publish_articles",
        fields=FIELDS,
        task_path="proc.tasks.task_migrate_and_publish_articles",
        group=GROUP_ARTICLES,
        label=_("Migrate and publish articles"),
        description=_(
            "Migrates the articles of the selected journals and issues and "
            "publishes them on QA and production. Can also clean up invalid "
            "records before the migration."
        ),
        children=(
            "task_migrate_and_publish_articles_by_journal",
            "task_fix_issue_articles",
            "task_migrate_and_publish_articles_by_issue",
            "task_publish_issue_articles",
            "task_publish_article",
            "task_sync_issue",
        ),
        sections=(
            Section(
                SECTION_SCOPE,
                (
                    "collection_acron_list",
                    "journal_acron_list",
                    "publication_year",
                    "issue_folder",
                    "status",
                ),
            ),
            Section(
                SECTION_OPTIONS,
                (
                    "force_update",
                    "force_import_acron_id_file",
                    "force_migrate_document_records",
                    "force_migrate_document_files",
                ),
            ),
            CLEANUP_SECTION,
            REPORT_SECTION,
        ),
        tracker_names=(
            "proc.tasks.task_migrate_and_publish_articles",
            "proc.tasks.task_migrate_and_publish_articles_by_journal",
        ),
        hidden_params={
            # as listas já cobrem os valores únicos
            "collection_acron": "Covered by “Collections”",
            "journal_acron": "Covered by “Journal acronyms”",
            "valid_status": VALID_STATUS_HIDDEN,
            "skip_migrate_pending_document_records": "Reserved, not used",
        },
    ),
    LaunchableTask(
        key="publish_articles",
        fields=FIELDS,
        task_path="proc.tasks.task_publish_articles",
        group=GROUP_ARTICLES,
        label=_("Publish articles"),
        description=_(
            "Publishes the articles already migrated, issue by issue "
            "(no migration)."
        ),
        children=("task_publish_issue_articles", "task_publish_article"),
        sections=(
            Section(
                SECTION_SCOPE,
                (
                    "collection_acron",
                    "journal_acron",
                    "publication_year",
                    "issue_folder",
                    "status",
                ),
            ),
            Section(SECTION_OPTIONS, ("force_update",)),
        ),
        tracker_names=("proc.tasks.task_publish_articles",),
        hidden_params={
            "issue_proc_id": "Internal identifier",
            "verify": "Received but not used by the task",
            "timeout": "Received but not used by the task",
        },
    ),
    LaunchableTask(
        key="check_articles_availability",
        fields=FIELDS,
        task_path="proc.tasks.task_check_articles_availability",
        group=GROUP_CHECKS,
        label=_("Check articles availability"),
        description=_(
            "Checks whether the pages of the selected articles are available "
            "on the websites and updates their status."
        ),
        children=("task_check_article_webpages",),
        tracker_names=("proc.tasks.task_check_articles_availability",),
        sections=(
            Section(
                SECTION_SCOPE,
                (
                    "collection_acron",
                    "issn_print",
                    "issn_electronic",
                    "publication_year",
                    "issue_folder",
                    "article_pid_v3",
                ),
            ),
            Section(SECTION_OPTIONS, ("force_update", "timeout")),
        ),
    ),
    LaunchableTask(
        key="track_classic_website_article_pids",
        fields=FIELDS,
        task_path="proc.tasks.task_track_classic_website_article_pids",
        group=GROUP_CHECKS,
        label=_("Track article PIDs of the classic website"),
        description=_(
            "Tracks the article PIDs and page URLs of the classic website, "
            "collection by collection."
        ),
        children=(
            "task_track_classic_website_article_pids_for_collection",
            "task_track_article_page_url_and_content",
        ),
        sections=(
            Section(SECTION_SCOPE, ("collection_acron",)),
            Section(SECTION_OPTIONS, ("force_update", "timeout")),
        ),
        tracker_names=("proc.tasks.task_track_classic_website_article_pids",),
    ),
)

register(*PARENT_TASKS)
