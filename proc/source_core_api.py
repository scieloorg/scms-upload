"""
Módulo responsável pela busca e processamento de dados da API Core externa.
"""

import logging
import sys
from abc import ABC, abstractmethod

from django.utils.translation import gettext_lazy as _
from django.conf import settings
from django.db.models import Q

from collection.models import Collection
from core.utils.requester import fetch_data
from issue.models import Issue
from journal.models import (
    Institution,
    Journal,
    JournalCollection,
    JournalHistory,
    OfficialJournal,
    Owner,
    Publisher,
    Sponsor,
    Subject,
)
from location.models import Location
from pid_provider.models import PidProviderConfig
from proc.exceptions import IssuePidMismatchError, ProcBaseException
from proc.models import IssueProc, JournalProc
from tracker import choices as tracker_choices
from tracker.models import UnexpectedEvent

# Constantes específicas da Core API
try:
    DEFAULT_CORE_TIMEOUT = 15
    CORE_TIMEOUT = int(
        PidProviderConfig.objects.filter(timeout__isnull=False).first().timeout
        or DEFAULT_CORE_TIMEOUT
    )
except Exception as e:
    CORE_TIMEOUT = DEFAULT_CORE_TIMEOUT


# Exceções específicas da Core API
class FetchMultipleJournalsError(ProcBaseException):
    """Erro quando a API retorna múltiplos journals para uma consulta específica."""

    pass


class UnableToGetJournalDataFromCoreError(ProcBaseException):
    """Erro ao obter dados de journal da API Core."""

    pass


class FetchJournalDataException(ProcBaseException):
    """Erro genérico ao buscar dados de journal da API."""

    pass


class FetchIssueDataException(ProcBaseException):
    """Erro genérico ao buscar dados de issue da API."""

    pass


class BaseDataChecker(ABC):
    """Classe base abstrata com lógica comum de consulta local-first com fallback ao core."""

    model = None  # Journal ou Issue — definido nas subclasses
    key = None  # "journal" ou "issue" — definido nas subclasses

    def __init__(self, user):
        self._user = user
        self.core_communication_error = False

    @abstractmethod
    def get_local(self):
        """Consulta dados locais. Deve ser implementado pelas subclasses."""

    @abstractmethod
    def is_local_or_remote(self, obj):
        """Verifica se registro está atualizado. Deve ser implementado pelas subclasses."""
    
    @abstractmethod
    def fetch_from_core(self, **kwargs):
            """Consulta dados remotos e atualiza os dados locais. Deve ser implementado pelas subclasses."""
    
    def get_or_fetch(self, force_update=False):
        """Consulta dados locais; se inexistentes, consulta o core e tenta novamente."""

        if not force_update:
            # 1. consulta dados locais
            try:
                obj = self.get_local()
                if self.is_local_or_remote(obj) == "local":
                    return obj
            except self.model.DoesNotExist:
                pass

        # 2. dados locais inexistentes ou desatualizados, consulta dados remotos
        # e atualiza os dados locais com os dados remotos
        self.fetch_from_core()

        # 3. consulta dados locais novamente após a tentativa de busca remota
        try:
            return self.get_local()
        except self.model.DoesNotExist:
            return None

    def refresh(self, response):
        """Consulta dados remotos e atualiza response."""
        self.fetch_from_core()
        if self.core_communication_error:
            response["core_communication_error"] = True
            return

        # consulta dados locais após a atualização remota
        try:
            response[self.key] = self.get_local()
        except self.model.DoesNotExist:
            pass


class JournalDataChecker(BaseDataChecker):
    """Consulta e valida dados de journal usando dados locais e API do core."""

    model = Journal
    key = "journal"

    def __init__(self, journal_title, issn_electronic, issn_print, user):
        super().__init__(user)
        self.journal_title = journal_title
        self.issn_electronic = issn_electronic
        self.issn_print = issn_print

    @classmethod
    def from_xmltree(cls, xmltree, user):
        """Cria instância a partir de xmltree."""
        from packtools.sps.models.journal_meta import ISSN, Title

        xml = Title(xmltree)
        journal_title = xml.journal_title
        xml = ISSN(xmltree)
        issn_electronic = xml.epub
        issn_print = xml.ppub
        return cls(journal_title, issn_electronic, issn_print, user)

    def get_local(self):
        """Consulta dados locais de journal."""
        return Journal.get_registered(
            self.journal_title, self.issn_electronic, self.issn_print
        )

    def is_local_or_remote(self, obj):
        if not obj.core_synchronized:
            # core_synchronized = False força atualização
            return "remote"
        if obj.missing_fields:
            # indica ausencia de campos relevantes para o site público
            return "remote"
        if not JournalProc.objects.filter(journal=obj).exists():
            return "remote"
        return "local"

    def fetch_from_core(self, force_update=True):
        """Consulta dados remotos de journal e atualiza os dados locais."""
        self.core_communication_error = False
        try:
            fetch_and_create_journal(
                self._user,
                issn_electronic=self.issn_electronic,
                issn_print=self.issn_print,
                force_update=force_update,
            )
        except FetchJournalDataException as e:
            self.core_communication_error = True
            logging.warning(f"Core API communication failure for journal: {e}")

    def ensure_proc_exists(self, force_update):
        journal = self.get_or_fetch(force_update)

        if journal and JournalProc.objects.filter(journal=journal).exists():
            return journal

        raise JournalProc.DoesNotExist(
            f"JournalProc does not exist: {journal}"
        )


def fetch_and_create_journal(
    user,
    collection_acron=None,
    issn_electronic=None,
    issn_print=None,
    force_update=None,
):
    """
    Busca dados do journal na API Core e cria/atualiza as entidades correspondentes.
    Agora com suporte a paginação para processar todos os resultados.
    """
    # Conta os resultados primeiro para validação

    for result in fetch_journal_data_with_pagination(
        collection_acron,
        issn_electronic,
        issn_print,
    ):
        try:
            process_journal_result(
                user, result, force_update
            )
        except Exception as e:
            logging.exception(e)
            exc_type, exc_value, exc_traceback = sys.exc_info()
            UnexpectedEvent.create(
                e=e,
                exc_traceback=exc_traceback,
                detail={
                    "task": "proc.source_core_api",
                    "username": user.username,
                    "collection": collection_acron,
                    "issn_electronic": issn_electronic,
                    "issn_print": issn_print,
                    "force_update": force_update,
                    "data": result,
                },
            )


def fetch_journal_data_with_pagination(
    collection_acron=None,
    issn_electronic=None,
    issn_print=None,
):
    """
    Busca dados do journal na API Core com suporte a paginação.
    Retorna um gerador que yield cada resultado individualmente.
    """
    # Parâmetros iniciais
    params = {
        "issn_print": issn_print,
        "issn_electronic": issn_electronic,
        "collection": collection_acron,
    }
    params = {k: v for k, v in params.items() if v}

    url = settings.JOURNAL_API_URL
    if not url:
        return []
    while url:
        try:
            response = fetch_data(
                url=url,
                params=params,  # Params só na primeira requisição
                json=True,
                timeout=CORE_TIMEOUT,
            )
        except Exception as e:
            raise FetchJournalDataException(
                f"fetch_journal_data_with_pagination: {url} {params} {e}"
            )
        else:
            # Próxima URL (se existir)
            url = response.get("next")
            params = {}
            yield from response.get("results") or []


def process_journal_result(
    user, result, force_update=None
):
    """
    Processa um único resultado de journal da API e cria/atualiza as entidades correspondentes.
    """

    # Processa dados oficiais do journal
    official = result["official"]
    official_journal = OfficialJournal.create_or_update(
        title=official.get("title"),
        title_iso=official.get("iso_short_title"),
        issn_print=official.get("issn_print"),
        issn_electronic=official.get("issn_electronic"),
        issnl=official.get("issnl"),
        foundation_year=official.get("foundation_year"),
        user=user,
    )
    next_jt = result.get("next_journal_title")
    prev_jt = result.get("previous_journal_title")
    official_journal.add_related_journal(
        prev_jt.get("previous_journal_title") if isinstance(prev_jt, dict) else prev_jt,
        next_jt.get("next_journal_title") if isinstance(next_jt, dict) else next_jt,
    )

    # Cria/atualiza o journal
    try:
        journal = Journal.get_registered(
            journal_title=result.get("title"),
            issn_electronic=official.get("issn_electronic"),
            issn_print=official.get("issn_print"),
        )
    except Journal.DoesNotExist:
        journal = Journal.create_or_update(
            user=user,
            official_journal=official_journal,
            title=result.get("title"),
            short_title=result.get("short_title"),
        )
    journal.core_synchronized = False
    journal.contact_address = result.get("contact_address")
    journal.contact_name = result.get("contact_name")
    # Atualiza campos adicionais do journal
    journal.license_code = result.get("journal_use_license")
    journal.nlm_title = result.get("nlm_title")
    journal.doi_prefix = result.get("doi_prefix")
    journal.wos_areas = result.get("wos_areas", [])
    journal.logo_url = result.get("url_logo")
    journal.submission_online_url = result.get("submission_online_url")

    # Processa location -> contact_location
    loc_data = result.get("location") or {}
    if loc_data:
        city_name = loc_data.get("city_name")
        country_name = loc_data.get("country_name")
        if city_name or country_name:
            contact_loc = Location.create_or_update(
                user,
                city_name=city_name,
                state_name=loc_data.get("state_name"),
                state_acronym=loc_data.get("state_acronym"),
                country_name=country_name,
                country_acronym=loc_data.get("country_acronym"),
            )
            journal.contact_location = contact_loc
    journal.save()

    journal.journal_email.all().delete()
    for item in result.get("email") or []:
        journal.add_email(item)

    # Processa subjects
    journal.subject.clear()
    for item in result.get("subject") or []:
        journal.subject.add(Subject.create_or_update(user, item["value"]))

    institution_names = set()
    for item in result.get("publisher") or []:
        if not item["name"]:
            continue
        institution_names.add(item["name"])

    # Processa owners
    for item in result.get("owner") or []:
        if not item["name"]:
            continue
        institution_names.add(item["name"])

    for item in result.get("sponsor") or []:
        if not item["name"]:
            continue
        institution_names.add(item["name"])

    institutions = {}
    for name in institution_names:
        institutions[name] = Institution.get_or_create(
            inst_name=name,
            inst_acronym=None,
            level_1=None,
            level_2=None,
            level_3=None,
            location=None,
            user=user,
        )

    # Processa publishers
    journal.publisher.clear()
    for item in result.get("publisher") or []:
        institution = institutions.get(item["name"])
        if not institution:
            continue
        journal.publisher.add(Publisher.create_or_update(user, journal, institution))

    # Processa owners
    journal.owner.clear()
    for item in result.get("owner") or []:
        institution = institutions.get(item["name"])
        if not institution:
            continue
        journal.owner.add(Owner.create_or_update(user, journal, institution))

    journal.sponsor.clear()
    for item in result.get("sponsor") or []:
        institution = institutions.get(item["name"])
        if not institution:
            continue
        journal.sponsor.add(Sponsor.create_or_update(user, journal, institution))

    no_lang = []
    for item in result.get("mission"):
        if not item["language"]:
            no_lang.append(item["rich_text"])
            continue
        if no_lang:
            item["rich_text"] = "\n".join(no_lang) + "\n" + item["rich_text"]

        journal.add_mission(user, item["language"], item["rich_text"])
        no_lang = []

    # Processa dados específicos do SciELO
    scielo_journals = result.get("scielo_journal") or []
    if len(scielo_journals) == 0:
        raise ValueError(
            _("Missing SciELO Journal {} registration at core.scielo.org").format(
                journal
            )
        )

    ignore_collection_doesnotexist = len(scielo_journals) > 1

    collection = None
    for item in scielo_journals:
        try:
            collection = Collection.objects.get(acron=item["collection_acron"])
        except Collection.DoesNotExist:
            if ignore_collection_doesnotexist:
                # journal está presente em mais de uma coleção, mas a instância de Upload
                # não necessariamente gerencia o periódico em todas as coleções
                continue
            raise

        # Processa histórico do journal
        journal_collection = JournalCollection.create_or_update(
            user, collection, journal
        )
        for jh in item.get("journal_history") or []:
            JournalHistory.create_or_update(
                user,
                journal_collection,
                jh["event_type"],
                jh["year"],
                jh["month"],
                jh["day"],
                jh["interruption_reason"],
            )

        journal_proc = JournalProc.get_or_create(user, collection, item["issn_scielo"])
        journal_proc.update(
            user=user,
            journal=journal,
            acron=item["journal_acron"],
            title=journal.title,
            availability_status=item.get("status") or "C",
            migration_status=tracker_choices.PROGRESS_STATUS_DONE,
            force_update=force_update,
        )

    if not collection:
        raise ValueError(
            _("Unable to get journal collection data for {}").format(
                journal
            )
        )
    journal.core_synchronized = True
    journal.save()

    # TODO: Campos da API não processados ainda:
    # - copyright (array)
    # - table_of_contents (array)
    # - text_language (array)
    # - title_in_database (array)
    # - crossmark_policy (array)
    # - other_titles

    return journal


class IssueDataChecker(BaseDataChecker):
    """Consulta e valida dados de issue usando dados locais e API do core."""

    model = Issue
    key = "issue"

    def __init__(self, journal, publication_year, volume, suppl, number, user):
        super().__init__(user)
        self.core_issue_errors = []
        self._journal = journal
        self.publication_year = publication_year
        self.volume = volume
        self.suppl = suppl
        self.number = number

    @classmethod
    def from_xmltree(cls, xmltree, user, journal):
        """Cria instância a partir de xmltree."""
        from packtools.sps.models.dates import ArticleDates
        from packtools.sps.models.front_articlemeta_issue import ArticleMetaIssue

        xml = ArticleDates(xmltree)
        try:
            publication_year = xml.collection_date["year"]
        except (TypeError, KeyError, ValueError):
            try:
                publication_year = xml.article_date["year"]
            except (TypeError, KeyError, ValueError):
                publication_year = None

        xml = ArticleMetaIssue(xmltree)
        return cls(journal, publication_year, xml.volume, xml.suppl, xml.number, user)

    def is_local_or_remote(self, obj):
        if not IssueProc.objects.filter(issue=obj).exists():
            return "remote"
        return "local"
    
    def get_local(self):
        """Consulta dados locais de issue."""
        return Issue.get(
            journal=self._journal,
            volume=self.volume,
            supplement=self.suppl,
            number=self.number,
        )

    def fetch_from_core(self):
        """Consulta dados remotos de issue e atualiza os dados locais."""
        self.core_communication_error = False
        self.core_issue_errors = []
        try:
            self.core_issue_errors = fetch_and_create_issues(
                self._journal,
                self.publication_year,
                self.volume,
                self.suppl,
                self.number,
                self._user,
            ) or []
        except FetchIssueDataException as e:
            self.core_communication_error = True
            logging.warning(f"Core API communication failure for issue: {e}")

    def ensure_proc_exists(self, force_update=False):
        """
        Verifica e garante a existência de IssueProc para o issue.

        Args:
            user: O usuário que executa a operação
            issue: O issue que deve ter um IssueProc

        Returns:
            True se IssueProc existe

        Raises:
            IssueProc.DoesNotExist: Se não foi possível criar IssueProc
        """
        issue = self.get_or_fetch(force_update)

        if issue and IssueProc.objects.filter(issue=issue).exists():
            return issue

        raise IssueProc.DoesNotExist(
            f"IssueProc does not exist: {issue}"
        )


def fetch_and_create_issues(journal, pub_year, volume, suppl, number, user):
    """
    Busca dados de issues na API Core e cria/atualiza as entidades correspondentes.
    Agora com suporte a paginação para processar todos os resultados.

    Returns:
        lista das exceções de process_issue_result (ex.: IssuePidMismatchError,
        quando o core não informa o PID do fascículo para alguma coleção)
    """
    errors = []
    if not settings.ISSUE_API_URL:
        return errors
    if journal:
        issn_print = journal.official_journal.issn_print
        issn_electronic = journal.official_journal.issn_electronic

        # Processa issues com paginação
        for result in fetch_issue_data_with_pagination(
            issn_print=issn_print,
            issn_electronic=issn_electronic,
            pub_year=pub_year,
            volume=volume,
            suppl=suppl,
            number=number,
        ):
            try:
                process_issue_result(user, journal, result)
            except Exception as e:
                errors.append(e)
                logging.exception(e)
                exc_type, exc_value, exc_traceback = sys.exc_info()
                UnexpectedEvent.create(
                    e=e,
                    exc_traceback=exc_traceback,
                    detail={
                        "task": "proc.source_core_api.fetch_and_create_issues",
                        "username": user.username,
                        "issn_print": issn_print,
                        "issn_electronic": issn_electronic,
                        "pub_year": pub_year,
                        "volume": volume,
                        "suppl": suppl,
                        "number": number,
                        "data": result,
                    },
                )
    return errors


def fetch_issue_data_with_pagination(
    issn_print=None,
    issn_electronic=None,
    pub_year=None,
    volume=None,
    suppl=None,
    number=None,
):
    """
    Busca dados de issues na API Core com suporte a paginação.
    Retorna um gerador que yield cada resultado individualmente.

    pub_year é enviado como from_publication_year e until_publication_year
    (a API não tem filtro de ano exato); suppl é enviado como supplement.
    """
    # Parâmetros iniciais
    params = {
        "issn_print": issn_print,
        "issn_electronic": issn_electronic,
        "from_publication_year": pub_year,
        "until_publication_year": pub_year,
        "volume": volume,
        "supplement": suppl,
        "number": number,
    }
    params = {k: v for k, v in params.items() if v not in (None, "")}

    url = settings.ISSUE_API_URL
    if not url:
        return []

    while url:
        try:
            response = fetch_data(
                url=url,
                params=params,  # Params só na primeira requisição
                json=True,
                timeout=CORE_TIMEOUT,
            )
        except Exception as e:
            raise FetchIssueDataException(
                f"fetch_issue_data_with_pagination: {url} {params} {e}"
            )
        else:
            # Próxima URL (se existir)
            url = response.get("next")
            params = {}
            yield from response.get("results") or []


def process_issue_result(user, journal, result):
    """
    Processa um único resultado de issue da API e cria/atualiza as entidades correspondentes.
    """
    logging.info(
        f"process_issue_result: {journal} {result.get('volume')} {result.get('number')} {result.get('supplement')}"
    )

    # Cria/atualiza o issue com todos os campos da API
    issue = Issue.create_or_update(
        user,
        journal=journal,
        volume=result.get("volume"),
        supplement=result.get("supplement"),
        number=result.get("number"),
        publication_year=result.get("year"),
        order=result.get("order"),
        issue_pid_suffix=result.get("issue_pid_suffix"),
        is_continuous_publishing_model=result.get("is_continuous_publishing_model"),
        total_documents=result.get("total_documents"),
    )

    # Atualiza campos adicionais do issue se disponíveis na API
    save = False
    if hasattr(issue, "season") and result.get("season"):
        issue.season = result.get("season")
        save = True
    if hasattr(issue, "month") and result.get("month"):
        issue.month = result.get("month")
        save = True
    if save:
        issue.save()

    issue_pids = get_issue_pids_by_collection(result)
    missing = []
    conflicts = []
    multiple = []
    for journal_proc in JournalProc.objects.filter(journal=journal):
        collection_acron = journal_proc.collection.acron
        # o PID do fascículo é obtido do core; o Upload não o monta
        pid = issue_pids.get(collection_acron)
        if not pid:
            missing.append(collection_acron)
            continue
        if journal_proc.pid and not pid.startswith(journal_proc.pid):
            conflicts.append({
                "collection": collection_acron,
                "issue_proc_id": None,
                "local_pid": None,
                "core_pid": pid,
            })
            continue

        # IssueProc do fascículo na coleção e IssueProc com o PID do core
        issue_procs = {
            item.id: item
            for item in IssueProc.objects.filter(
                Q(issue=issue) | Q(pid=pid),
                collection=journal_proc.collection,
            )
        }
        if not issue_procs:
            IssueProc.create_from_journal_proc_and_issue(
                user,
                journal_proc,
                issue,
                pid,
            )
            continue

        if len(issue_procs) > 1:
            # mais de um IssueProc (PID divergente e/ou PID do core em uso
            # por outro Issue): a correção é feita no core
            multiple.append({
                "collection": collection_acron,
                "core_pid": pid,
                "issue_procs": [
                    {
                        "issue_proc_id": item.id,
                        "local_pid": item.pid,
                        "issue_id": item.issue_id,
                    }
                    for item in issue_procs.values()
                ],
            })
            continue

        issue_proc = list(issue_procs.values())[0]
        if issue_proc.pid != pid:
            # IssueProc com PID montado pelo Upload: não é alterado aqui
            conflicts.append({
                "collection": collection_acron,
                "issue_proc_id": issue_proc.id,
                "local_pid": issue_proc.pid,
                "core_pid": pid,
            })
            continue

        if issue_proc.issue_id and issue_proc.issue_id != issue.id:
            # PID do core já usado por outro Issue (Issue duplicado)
            multiple.append({
                "collection": collection_acron,
                "core_pid": pid,
                "issue_procs": [{
                    "issue_proc_id": issue_proc.id,
                    "local_pid": issue_proc.pid,
                    "issue_id": issue_proc.issue_id,
                }],
            })
            continue

        if issue_proc.issue_id != issue.id or issue_proc.journal_proc_id != journal_proc.id:
            # IssueProc com o PID do core (ex.: migrado) sem vínculo completo
            IssueProc.create_from_journal_proc_and_issue(
                user,
                journal_proc,
                issue,
                pid,
            )

    if missing or conflicts or multiple:
        raise IssuePidMismatchError(issue, missing, conflicts, multiple)

    # TODO: Processar campos adicionais da API de issues:
    # - sections (array) - seções do issue
    # - issue_titles (array) - títulos específicos
    # - bibliographic_strips (array) - strips bibliográficas
    # - license (array) - licenças específicas do issue


def get_issue_pids_by_collection(result):
    """
    Retorna {acron da coleção: PID do fascículo} a partir de legacy_issue
    da API de fascículos do core.
    Exemplo: [{"pid": "0044-596720230001", "collection": "scl"}]
    """
    return {
        item["collection"]: item["pid"]
        for item in result.get("legacy_issue") or []
        if item.get("collection") and item.get("pid")
    }


# TODO FUTURO - Campos da API de Issues não processados ainda:
# Os seguintes campos estão disponíveis na API de issues mas ainda não são processados:
#
# 2. sections: Array de seções do issue com códigos e textos multilíngue
#    Exemplo: [{"text": "Original Articles", "code": "AA670", "language": "en", ...}]
#
# 3. issue_titles: Array de títulos específicos do issue (se houver)
#
# 4. bibliographic_strips: Array de strips bibliográficas em diferentes idiomas
#    Exemplo: [{"text": "Acta Amaz., vol.53, no.1, Manaus, Jan./Mar., 2023", "language": "en"}]
#
# 5. license: Array de licenças específicas do issue (se diferentes do journal)
#
# Para implementar esses campos no futuro, será necessário:
# - Criar modelos para IssueSection, IssueBibliographicStrip, etc. ou
# - Adicionar campos JSON no modelo Issue para armazenar esses dados
# - Implementar processamento desses campos na função process_issue_result
