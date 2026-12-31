import logging

from django.utils.translation import gettext_lazy as _

from publication.api.publication import PublicationAPI
from publication.utils.issue import build_issue


class IssueSyncError(Exception): ...


def publish_issue(issue_proc, api_data):
    issue = issue_proc.issue
    issue_id = issue_proc.pid
    if not issue_proc.journal_proc:
        raise ValueError(
            f"IssueProc {issue_proc} has no journal_proc. Run the issue migration first"
        )
    if not issue:
        raise ValueError(
            f"IssueProc {issue_proc} has no issue. Run the issue migration first"
        )
    journal_id = issue_proc.journal_proc.pid

    data = {}
    builder = IssuePayload(data)
    build_issue(builder, issue_proc.bundle_id, issue, issue_id)

    api = PublicationAPI(**api_data)
    response = api.post_data(data, {"journal_id": journal_id})

    sync_issue_resp = sync_issue(issue_proc, api_data)
    response.update(sync_issue_resp)
    return response


def sync_issue(issue_proc, api_data):
    issue = issue_proc.issue

    response = {}
    
    try:
        api = PublicationAPI(**api_data)
        if not api.post_data_url:
            return {}

        url = api.post_data_url
        if not url.endswith("/issue/sync"):
            url = url.replace("/article", "/issue").replace("/journal", "/issue")
            url += "/sync"

        api.post_data_url = url
        issue_sync_payload = {
            "issue_id": issue_proc.bundle_id,
            "articles_id": issue.get_article_ids(issue_proc.collection),
        }
        response["issue_sync"] = api.post_data(issue_sync_payload)
    except Exception as e:
        logging.error(
            _("Error syncing issue %s: %s"), issue_proc.bundle_id, str(e)
        )
        response["issue_sync_error"] = str(e)
    return response


def sync_issue_on_website(issue_proc, website):
    """
    ``sync_issue`` em um site (``WebSiteConfiguration``), que exclui do site
    os artigos que não estão mais no fascículo. Levanta ``IssueSyncError`` se
    o site não confirma a sincronização, pois ``sync_issue`` não avisa a falha.

    Retorna os pids v3 dos artigos excluídos do site.
    """
    response = sync_issue(issue_proc, website.get_data(content_type="issue"))
    result = response.get("issue_sync") or {}
    if result.get("result") != "OK":
        reason = (
            response.get("issue_sync_error")
            or result.get("error")
            or "the website has no URL to publish issues or did not confirm"
        )
        raise IssueSyncError(
            f"Unable to sync issue {issue_proc} on {website}: {reason}"
        )
    return result.get("removed_articles") or []


class IssuePayload:
    """
    {
        "publication_year": "1998",
        "volume": "29",
        "number": "3",
        "publication_months": {
            "range": [
                9,
                9
            ]
        },
        "pid": "1678-446419980003",
        "id": "1678-4464-1998-v29-n3",
        "created": "1998-09-01T00:00:00.000000Z",
        "updated": "2020-04-28T20:16:24.459467Z"
    }
    """

    def __init__(self, data=None):
        self.data = data
        self._has_docs = None

    def add_dates(self, created, updated):
        self.data["created"] = created.isoformat()
        if updated:
            self.data["updated"] = updated.isoformat()

    def add_ids(self, issue_id):
        # "1678-4464-1998-v29-n3"
        self.data["id"] = issue_id
        # self.data["iid"] = issue_id

    def add_order(self, order):
        self.data["order"] = order

    def add_pid(self, pid):
        # "1678-446419980003"
        self.data["pid"] = pid

    def add_publication_date(self, year, start_month, end_month):
        # nao está sendo usado
        # self.data["start_month"] = start_month
        # self.data["end_month"] = end_month
        self.data["publication_year"] = str(year)
        if start_month or end_month:
            try:
                start_month = int(start_month or end_month)
                end_month = int(end_month or start_month)
                self.data["publication_months"] = {"range": [start_month, end_month]}
            except (TypeError, ValueError):
                pass

    def add_identification(self, volume, number, supplement):
        if volume:
            self.data["volume"] = volume
        if supplement is not None:
            self.data["supplement"] = supplement
            self.data["type"] = "supplement"
        if number:
            self.data["number"] = number
            if "spe" in number:
                self.data["type"] = "special"
                # self.data["spe_text"] = number.split("spe")[-1]
            elif number == "ahead":
                self.data["type"] = "ahead"
            else:
                self.data["type"] = "regular"
        elif not supplement:
            self.data["type"] = "volume_issue"

    @property
    def has_docs(self):
        return self._has_docs

    @has_docs.setter
    def has_docs(self, documents):
        self._has_docs = documents

    def identify_outdated_ahead(self):
        if self.data["type"] == "ahead" and not self.has_docs:
            """
            Caso não haja nenhum artigo no bundle de ahead, ele é definido como
            ``outdated_ahead``, para que não apareça na grade de fascículos
            """
            self.data["type"] = "outdated_ahead"

    def add_journal(self, journal_id):
        self.data["journal_id"] = journal_id
