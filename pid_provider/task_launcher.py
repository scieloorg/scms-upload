"""
Tasks de ``pid_provider.tasks`` que podem ser disparadas pela interface web
do admin (ver ``tracker.launcher``).
"""

from django.utils.translation import gettext_lazy as _

from proc.task_launcher import FIELDS as PROC_FIELDS
from proc.task_launcher import GROUP_ARTICLES, SECTION_OPTIONS, SECTION_SCOPE
from tracker.launcher import Field, LaunchableTask, Section, register
from tracker.launcher.fields import BOOL

FIELDS = {
    "collection_acron": PROC_FIELDS["collection_acron"],
    "journal_acron": PROC_FIELDS["journal_acron"],
    "publication_year": PROC_FIELDS["publication_year"],
    "simulate": Field(
        BOOL,
        _("Simulate"),
        _(
            "Only reports which records would be merged, without changing "
            "anything. Uncheck it to merge the records."
        ),
        initial=True,
    ),
}

UNITE_RECORDS = LaunchableTask(
    key="unite_records_of_same_article",
    fields=FIELDS,
    task_path="pid_provider.tasks.task_unite_records_of_same_article",
    group=GROUP_ARTICLES,
    label=_("Merge PID records of the same article"),
    description=_(
        "Merges the records of an article that is in more than one collection "
        "and received different PIDs v3. The record of the national collection "
        "and its PID v3 are kept, and the other PID v3 becomes an alternative "
        "PID. Choose the other collection and its journal acronym."
    ),
    sections=(
        Section(
            SECTION_SCOPE, ("collection_acron", "journal_acron", "publication_year")
        ),
        Section(
            SECTION_OPTIONS,
            ("simulate",),
            warning=_(
                "Merging records cannot be undone. Run the simulation first and "
                "check its result."
            ),
        ),
    ),
    tracker_names=("pid_provider.tasks.task_unite_records_of_same_article",),
)

register(UNITE_RECORDS)
