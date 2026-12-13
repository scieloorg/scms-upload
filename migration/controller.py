import logging
import os
import sys
import traceback
from zipfile import ZIP_DEFLATED, ZipFile

from django.utils.translation import gettext_lazy as _
from packtools.sps.models.article_and_subarticles import ArticleAndSubArticles
from packtools.sps.models.v2.article_assets import ArticleAssets
from packtools.sps.pid_provider.xml_sps_lib import XMLWithPre
from scielo_classic_website import classic_ws
from scielo_classic_website.iid2json.id_file import ClassicIdFile

from article.models import Article
from collection.models import Language
from core.controller import parse_yyyymmdd
from htmlxml.models import HTMLXML
from institution.models import Institution
from issue.models import TOC, Issue, TocSection
from issue.publication_months import get_months_from_season, get_publication_months
from journal.models import (
    Journal,
    JournalCollection,
    JournalHistory,
    Mission,
    OfficialJournal,
    Owner,
    Publisher,
    Subject,
)
from location.models import Location
from migration.models import (
    ClassicWebsiteConfiguration,
    IdFileRecord,
    JournalAcronIdFile,
    MigratedArticle,
    MigratedFile,
)
from tracker import choices as tracker_choices
from tracker.models import UnexpectedEvent, format_traceback

def get_classic_website_config(collection_acron):
    return ClassicWebsiteConfiguration.objects.get(collection__acron=collection_acron)


def create_or_update_journal(
    user,
    journal_proc,
    force_update,
    **kwargs,
):
    """
    Create/update OfficialJournal, JournalProc e Journal
    """
    params = {}
    try:
        journal_proc_event = journal_proc.start(user, "create_or_update_journal")
        collection = journal_proc.collection

        migrated_data = journal_proc.migrated_data
        if not migrated_data:
            raise ValueError(f"Missing migrated_data for {journal_proc}")

        journal_data = migrated_data.data
        # obtém classic website journal
        classic_website_journal = classic_ws.Journal(journal_data)

        year, month, day = parse_yyyymmdd(classic_website_journal.first_year)
    except Exception as e:
        logging.exception(f"Exception: create_or_update_journal: 1: {e}")
        exc_type, exc_value, exc_traceback = sys.exc_info()
        journal_proc_event.finish(
            user,
            completed=False,
            exception=e,
            exc_traceback=exc_traceback,
        )
        raise e

    try:
        eissn = classic_website_journal.electronic_issn
        pissn = classic_website_journal.print_issn
        params = dict(
            issn_electronic=eissn,
            issn_print=pissn,
            title=classic_website_journal.title,
            title_iso=classic_website_journal.title_iso,
            foundation_year=year,
        )
        if not eissn and not pissn:
            raise ValueError(
                f"Before migrating, use Title Manager or SciELO Manager to complete print ISSN and/or electronic ISSN for {classic_website_journal.title}"
            )
        official_journal = OfficialJournal.create_or_update(user=user, **params)
        official_journal.add_related_journal(
            classic_website_journal.previous_title,
            classic_website_journal.next_title,
        )

    except Exception as e:
        logging.exception(f"Exception: create_or_update_journal: 2: {e}")
        exc_type, exc_value, exc_traceback = sys.exc_info()
        params["event"] = "OfficialJournal.create_or_update"
        journal_proc_event.finish(
            user,
            completed=False,
            detail=params,
            exception=e,
            exc_traceback=exc_traceback,
        )
        raise e

    try:
        params = dict(
            short_title=classic_website_journal.abbreviated_title,
            title=classic_website_journal.title,
            journal_acron=classic_website_journal.acronym,
        )
        journal = Journal.create_or_update(
            user=user,
            official_journal=official_journal,
            **params,
        )
        journal.license_code = classic_website_journal.permissions
        journal.nlm_title = classic_website_journal.title_nlm
        journal.doi_prefix = None
        raw_names = classic_website_journal.raw_publisher_names or []
        journal.contact_name = "; ".join([str(name) for name in raw_names if name])
        journal.contact_location = Location.create_or_update(
            user=user,
            city_name=classic_website_journal.publisher_city,
            state_acronym=classic_website_journal.publisher_state,
            country_acronym=classic_website_journal.publisher_country,
        )
        journal.contact_address = ", ".join(classic_website_journal.publisher_address)
        journal.add_email(classic_website_journal.publisher_email)
        # core wos_areas
        journal.wos_areas = classic_website_journal.wos_subject_areas
        journal.save()

    except Exception as e:
        try:
            if journal and hasattr(journal, 'contact_address') and journal.contact_address:
                logging.info(len(journal.contact_address))
        except:
            pass
        logging.exception(f"Exception: create_or_update_journal: 3: {e}")
        exc_type, exc_value, exc_traceback = sys.exc_info()
        params["event"] = "Journal.create_or_update"
        journal_proc_event.finish(
            user,
            completed=False,
            detail=params,
            exception=e,
            exc_traceback=exc_traceback,
        )
        raise e

    try:
        missions = {}
        for item in classic_website_journal.mission:
            text = item["text"]
            lang = item["language"]
            missions.setdefault(lang, [])
            missions[lang].append(text)

            for lang, text in missions.items():
                language = Language.get_or_create(name=None, code2=lang, creator=user)
                journal.mission.add(
                    Mission.create_or_update(user, journal, language, "\n".join(text))
                )
    except Exception as e:
        logging.exception(f"Exception: create_or_update_journal: 4: {e}")
        exc_type, exc_value, exc_traceback = sys.exc_info()
        journal_proc_event.finish(
            user,
            completed=False,
            detail={"missions": missions, "advice": "Remove line breaks"},
            exception=e,
            exc_traceback=exc_traceback,
        )
        raise e

    try:
        for code in classic_website_journal.subject_areas:
            journal.subject.add(Subject.create_or_update(user, code))
    except Exception as e:
        logging.exception(f"Exception: create_or_update_journal: 5: {e}")
        exc_type, exc_value, exc_traceback = sys.exc_info()
        journal_proc_event.finish(
            user,
            completed=False,
            detail={"subject_areas": classic_website_journal.subject_areas},
            exception=e,
            exc_traceback=exc_traceback,
        )
        raise e

    try:
        for publisher_name in (classic_website_journal.raw_publisher_names or []):
            institution = Institution.get_or_create(
                inst_name=publisher_name,
                inst_acronym=None,
                level_1=None,
                level_2=None,
                level_3=None,
                location=None,
                user=user,
            )
            journal.owner.add(Owner.create_or_update(user, journal, institution))
            journal.publisher.add(
                Publisher.create_or_update(user, journal, institution)
            )
    except Exception as e:
        logging.exception(f"Exception: create_or_update_journal: 6: {e}")
        exc_type, exc_value, exc_traceback = sys.exc_info()
        journal_proc_event.finish(
            user,
            completed=False,
            detail={"publisher_name": classic_website_journal.raw_publisher_names},
            exception=e,
            exc_traceback=exc_traceback,
        )
        raise e

    try:
        jc = JournalCollection.create_or_update(user, collection, journal)
        create_journal_history(user, jc, classic_website_journal)
    except Exception as e:
        logging.exception(f"Exception: create_or_update_journal: 7: {e}")
        exc_type, exc_value, exc_traceback = sys.exc_info()
        journal_proc_event.finish(
            user,
            completed=False,
            detail={"status_history": classic_website_journal.status_history},
            exception=e,
            exc_traceback=exc_traceback,
        )
        raise e

    try:
        params = dict(
            acron=classic_website_journal.acronym,
            title=classic_website_journal.title,
            availability_status=classic_website_journal.current_status,
            migration_status=tracker_choices.PROGRESS_STATUS_DONE,
            force_update=force_update,
        )
        journal_proc.update(user=user, journal=journal, **params)
        journal_proc_event.finish(user, completed=True, detail=params)

    except Exception as e:
        logging.exception(f"Exception: create_or_update_journal: 8: {e}")
        exc_type, exc_value, exc_traceback = sys.exc_info()
        params["event"] = "journal_proc.update"
        journal_proc_event.finish(
            user,
            completed=False,
            detail=params,
            exception=e,
            exc_traceback=exc_traceback,
        )
        raise e
    # core_synchronized = True, inibe atualização via coleta do core.scielo.org,
    # pois os dados entraram via migração
    journal.core_synchronized = True
    journal.save()
    return journal


def create_journal_history(user, jc, classic_website_journal):
    status_items = {
        "D": "INTERRUPTED",
        "S": "INTERRUPTED",
        "C": "ADMITTED",
    }
    for event in classic_website_journal.status_history:
        # obtém year, month, day
        _date = event["date"]
        year, month, day = parse_yyyymmdd(_date)

        # obtém event_type
        _status = event["status"]
        event_type = status_items.get(_status)

        # obtém interruption_reason
        _reason = event.get("reason")
        interruption_reason = None
        if _status == "D":
            interruption_reason = "ceased"
        else:
            interruption_reason = _reason

        JournalHistory.create_or_update(
            user, jc, event_type, year, month, day, interruption_reason
        )


def create_or_update_issue(
    user,
    issue_proc,
    force_update,
    JournalProc,
):
    """
    Create/update Issue
    """
    classic_website_issue = classic_ws.Issue(issue_proc.migrated_data.data)

    try:
        journal_proc = JournalProc.get(
            collection=issue_proc.collection,
            pid=classic_website_issue.journal,
        )
    except JournalProc.DoesNotExist:
        raise ValueError(
            f"Unable to get journal_proc for issue_proc: collection={issue_proc.collection}, pid={classic_website_issue.journal}"
        )
    if not journal_proc.journal:
        raise ValueError(f"Missing JournalProc.journal for {journal_proc}")

    kwargs = _get_issue_params(user, journal_proc.journal, classic_website_issue)
    issue = issue_proc.issue
    if issue:
        issue.update(**kwargs)
    else:
        issue = Issue.create_or_update(**kwargs)

    _create_sections(user, issue, classic_website_issue)

    issue_proc.update(
        user=user,
        journal_proc=journal_proc,
        issue_folder=classic_website_issue.issue_label,
        issue=issue,
        migration_status=tracker_choices.PROGRESS_STATUS_DONE,
        force_update=force_update,
    )
    return issue


def _get_issue_publication_months(classic_website_issue):
    """
    Retorna (mês inicial, mês final) do fascículo do site clássico.

    Os meses são obtidos da legenda bibliográfica (v43, subcampo m, ex.:
    "Jan./Mar."), em qualquer idioma em que sejam reconhecidos; se a legenda
    não tem mês, usa o mês da data de publicação (v65, AAAAMMDD).
    """
    for item in classic_website_issue.bibliographic_strip or []:
        initial, final = get_months_from_season((item or {}).get("months"))
        if initial:
            return initial, final
    publication_date = classic_website_issue.publication_date or ""
    return get_publication_months(None, publication_date[4:6])


def _get_issue_params(user, journal, classic_website_issue):
    initial_month, final_month = _get_issue_publication_months(
        classic_website_issue
    )
    return dict(
        user=user,
        journal=journal,
        publication_year=classic_website_issue.publication_year,
        volume=classic_website_issue.volume,
        number=classic_website_issue.number,
        supplement=classic_website_issue.supplement,
        is_continuous_publishing_model=bool(
            not classic_website_issue.number and not classic_website_issue.supplement
        ),
        total_documents=classic_website_issue.total_documents,
        order=int(classic_website_issue.order[-4:]),
        issue_pid_suffix=classic_website_issue.order[-4:],
        publication_initial_month_number=initial_month,
        publication_final_month_number=final_month,
    )


def _create_sections(user, issue, classic_website_issue):
    toc = TOC.create_or_update(
        user,
        issue,
        ordered=True,
    )
    languages = {}
    for code, sections in classic_website_issue.sections_by_code.items():
        issue_section = None
        for section in sections:
            lang_code = section.get("language")
            text = section.get("text")
            # reduz consulta em banco de dados
            try:
                language = languages[lang_code]
            except KeyError:
                language = Language.get_or_create(
                    creator=user, 
                    code2=lang_code, 
                    text_to_detect_language=text,
                )
                languages[lang_code] = language
            sec = issue.journal.add_section(
                user,
                language=language,
                code=section.get("code"),
                text=text,
            )
            TocSection.create_or_update(user, toc, section.get("code"), sec)


def create_or_update_article(
    user,
    article_proc,
    force_update,
    **kwargs,
):
    """
    Create/update Issue
    """
    article = Article.create_or_update(
        user,
        article_proc.sps_pkg,
        issue=article_proc.issue_proc.issue,
        journal=article_proc.issue_proc.journal_proc.journal,
        collection=article_proc.collection,
    )
    article_proc.migrated_data.migration_status = tracker_choices.PROGRESS_STATUS_DONE
    article_proc.migration_status = tracker_choices.PROGRESS_STATUS_DONE
    article_proc.updated_by = user
    article_proc.save()
    return article


class XMLVersionXmlWithPreError(Exception): ...


def get_classic_website(collection_acron):
    try:
        config = ClassicWebsiteConfiguration.objects.get(
            collection__acron=collection_acron
        )
        bases_path = ""
        if config.bases_work_path:
            bases_path = os.path.join(os.path.dirname(config.bases_work_path), "bases")
        return classic_ws.ClassicWebsite(
            bases_path=bases_path,
            bases_work_path=config.bases_work_path,
            bases_translation_path=config.bases_translation_path,
            bases_pdf_path=config.bases_pdf_path,
            bases_xml_path=config.bases_xml_path,
            htdocs_img_revistas_path=config.htdocs_img_revistas_path,
            serial_path=config.serial_path,
            cisis_path=None,
            title_path=config.title_path,
            issue_path=config.issue_path,
            alternative_paths=config.alternative_htdocs_img_revistas_path,
        )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "function": "migration.controller.get_classic_website",
                "collection_acron": collection_acron,
            },
        )


def check_component_type(file):
    if file["type"] == "pdf":
        check = file["name"]
        try:
            check = check.replace(file["lang"] + "_", "")
        except (KeyError, TypeError):
            pass
        try:
            check = check.replace(file["key"], "")
        except (KeyError, TypeError):
            pass
        if check == ".pdf":
            return "rendition"
        return "supplmat"
    return file["type"]


def migrate_issue_files(user, collection, journal_acron, issue_folder, force_update):
    exceptions = []
    migrated_ids = []
    try:
        PARTS = {
            "before": "1",
            "after": "2",
        }
        classic_website = get_classic_website(collection.acron)
        if not classic_website:
            exceptions.append({
                "error": f"Classic website not found for collection {collection.acron}",
                "type": "ValueError"
            })
            return {"exceptions": exceptions, "migrated": migrated_ids}
        
        files_and_exceptions = classic_website.get_issue_folder_content(
            journal_acron,
            issue_folder,
        )
        # o mesmo arquivo pode ser retornado mais de uma vez
        # (ex.: arquivos de bases também encontrados como "asset");
        # mantém o primeiro, que tem o tipo mais específico
        processed_paths = set()
        for file in files_and_exceptions:
            exception = {}
            original_path = None
            try:
                if not file:
                    continue

                exception["file"] = file.get("path")
                if file.get("error"):
                    exception["error"] = file["error"]
                    exceptions.append(exception)
                    continue

                original_path = file["relative_path"]
                if original_path in processed_paths:
                    continue
                processed_paths.add(original_path)

                component_type = check_component_type(file)
                part = file.get("part")

                migrated_ids.append(
                    MigratedFile.create_or_update(
                        user=user,
                        collection=collection,
                        original_path=original_path,
                        source_path=file["path"],
                        component_type=component_type,
                        lang=file.get("lang"),
                        part=part and PARTS.get(part),
                        pkg_name=file.get("key"),
                        force_update=force_update,
                        content=file.get("content"),
                        file_datetime_iso=file.get("modified_date"),
                        basename=file.get("name"),
                    ).id
                )

            except Exception as e:
                exception["original_path"] = original_path
                exception["error"] = str(e)
                exception["type"] = str(type(e))
                exceptions.append(exception)

    except Exception as e:
        exceptions.append(
            {
                "files from": f"{journal_acron} {issue_folder}",
                "error": str(e),
                "type": str(type(e)),
            }
        )
    return {"exceptions": exceptions, "migrated": migrated_ids}


class PkgZipBuilder:
    def __init__(self, xml_with_pre):
        self.xml_with_pre = xml_with_pre
        self.sps_pkg_name = xml_with_pre.sps_pkg_name
        self.components = {}
        self.texts = {}
        self.replacements = {}

    def build_sps_package(
        self,
        output_folder,
        renditions,
        translations,
        main_paragraphs_lang,
        issue_proc,
    ):
        """
        A partir do XML original ou gerado a partir do HTML, e
        dos ativos digitais, todos registrados em MigratedFile,
        cria o zip com nome no padrão SPS (ISSN-ACRON-VOL-NUM-SUPPL-ARTICLE) e
        o armazena em SPSPkg.not_optimised_zip_file.
        Neste momento o XML não contém pid v3.
        """
        # gera nome de pacote padrão SPS ISSN-ACRON-VOL-NUM-SUPPL-ARTICLE

        sps_pkg_zip_path = os.path.join(output_folder, f"{self.sps_pkg_name}.zip")

        # cria pacote zip
        with ZipFile(sps_pkg_zip_path, "w", compression=ZIP_DEFLATED) as zf:

            # A partir do XML, obtém os nomes dos arquivos dos ativos digitais
            self._build_sps_package_add_assets(zf, issue_proc)

            # add renditions (pdf) to zip
            result = self._build_sps_package_add_renditions(
                zf, renditions, translations, main_paragraphs_lang
            )
            self.texts.update(result)

            # adiciona XML em zip
            self._build_sps_package_add_xml(zf)

        return sps_pkg_zip_path

    def _build_sps_package_add_renditions(
        self, zf, renditions, translations, main_paragraphs_lang
    ):
        xml = ArticleAndSubArticles(self.xml_with_pre.xmltree)
        xml_langs = []
        for item in xml.data:
            if item.get("lang"):
                xml_langs.append(item.get("lang"))

        pdf_langs = set()

        for rendition in renditions:
            try:
                if rendition.lang:
                    sps_filename = f"{self.sps_pkg_name}-{rendition.lang}.pdf"
                    pdf_lang = rendition.lang
                else:
                    sps_filename = f"{self.sps_pkg_name}.pdf"
                    pdf_lang = xml_langs[0]
                pdf_langs.add(pdf_lang)

                zf.write(rendition.file.path, arcname=sps_filename)

                self.components[sps_filename] = {
                    "lang": pdf_lang,
                    "legacy_uri": rendition.original_href,
                    "component_type": "rendition",
                }
            except Exception as e:
                exc_type, exc_value, exc_traceback = sys.exc_info()
                self.components[rendition.original_name] = {
                    "failures": format_traceback(exc_traceback),
                }
        html_langs = list(set(translations.keys()))
        try:
            if main_paragraphs_lang:
                html_langs.append(main_paragraphs_lang)
        except Exception as e:
            pass

        return {
            "xml_langs": xml_langs,
            "pdf_langs": list(pdf_langs),
            "html_langs": html_langs,
        }

    def _build_sps_package_add_assets(self, zf, issue_proc):
        self.replacements = {}
        not_found = []
        xml_assets = ArticleAssets(self.xml_with_pre.xmltree)
        for xml_graphic in xml_assets.items:
            try:
                if self.replacements.get(xml_graphic.xlink_href):
                    continue
                basename = os.path.basename(xml_graphic.xlink_href)
                name, ext = os.path.splitext(basename)                
                items = issue_proc.find_asset(basename, name)

                if not items.exists():
                    not_found.append(xml_graphic.xlink_href)
                    continue

                component_type = (
                    "supplementary-material"
                    if xml_graphic.is_supplementary_material
                    else "asset"
                )

                for asset in items:
                    # obtém o nome do arquivo no padrão sps
                    sps_filename = xml_graphic.name_canonical(self.sps_pkg_name).lower()

                    # se o nome canônico não tem extensão, obtém a extensão do arquivo original
                    _, sps_ext = os.path.splitext(sps_filename)
                    if not sps_ext:
                        _, asset_ext = os.path.splitext(asset.file.path)
                        if asset_ext:
                            sps_filename += asset_ext.lower()

                    # indica a troca de href original para o padrão SPS
                    self.replacements[xml_graphic.xlink_href] = sps_filename

                    # adiciona arquivo ao zip
                    zf.write(asset.file.path, arcname=sps_filename)

                    self.components[sps_filename] = {
                        "xml_elem_id": xml_graphic.id,
                        "legacy_uri": asset.original_href,
                        "component_type": component_type,
                    }

            except Exception as e:
                exc_type, exc_value, exc_traceback = sys.exc_info()
                self.components[xml_graphic.xlink_href] = {
                    "failures": format_traceback(exc_traceback),
                }

        xml_assets.replace_names(self.replacements)
        if not_found:
            logging.exception(f"build_sps_package not found {not_found}")
        for item in not_found:
            self.components[item] = {"failures": "Not found"}

    def _build_sps_package_add_xml(self, zf):
        try:
            sps_xml_name = self.sps_pkg_name + ".xml"
            zf.writestr(sps_xml_name, self.xml_with_pre.tostring(pretty_print=True))
            self.components[sps_xml_name] = {"component_type": "xml"}
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            self.components[sps_xml_name] = {
                "component_type": "xml",
                "failures": format_traceback(exc_traceback),
            }


def get_migrated_xml_with_pre(article_proc):
    origin = None
    try:
        obj = HTMLXML.get(migrated_article=article_proc.migrated_data)
        origin = "html"
    except HTMLXML.DoesNotExist:
        obj = article_proc.migrated_xml
        origin = "xml"

    try:
        xml_file_path = None
        xml_file_path = obj.file.path
        for item in XMLWithPre.create(path=xml_file_path):
            if article_proc.pid and item.v2 != article_proc.pid:
                # corrige ou adiciona pid v2 no XML nativo ou obtido do html
                # usando o valor do pid v2 do site clássico
                item.v2 = article_proc.pid

            order = str(int(article_proc.pid[-5:]))
            if not item.order or str(int(item.order)) != order:
                # corrige ou adiciona other pid no XML nativo ou obtido do html
                # usando o valor do "order" do site clássico
                item.order = article_proc.pid[-5:]
            return item
    except Exception as e:
        raise XMLVersionXmlWithPreError(
            _("Unable to get xml with pre from migrated article ({}) {}: {} {}").format(
                origin, xml_file_path, type(e), e
            )
        )


def import_journal_acron_id_records(
    user,
    journal_proc,
    force_update,
):
    """
    Para um dado JournalAcronIdFile, criar itens em IdFileRecord
    """
    exceptions = []
    source_path = None
    message = None
    tb = None
    journal_id_file_data = {}
    stats = {}
    issue_proc_id_list = []

    params = {
        "journal_acron": journal_proc.acron,
        "force_update": force_update,
    }

    try:
        collection = journal_proc.collection
        journal_acron = journal_proc.acron
        collection_acron = collection.acron

        classic_website = get_classic_website(collection_acron)
        source_path = os.path.join(
            classic_website.classic_website_paths.bases_work_path,
            journal_acron,
            journal_acron + ".id",
        )

        # raises FileNotFoundError (source_path)
        journal_id_file = JournalAcronIdFile.create_or_update(
            user=user,
            collection=collection,
            journal_acron=journal_acron,
            source_path=source_path,
        )

        if journal_id_file.has_changes(force_update=force_update):
            registered = None
            if not force_update:
                # (PID, data de atualização) dos artigos já migrados; os
                # demais itens são lidos e IdFileRecord.create_or_update só
                # atualiza os que mudaram
                registered = set(
                    MigratedArticle.objects.filter(
                        collection=collection,
                        pid__startswith=f"S{journal_proc.pid}",
                    ).values_list("pid", "isis_updated_date")
                )
            try:
                # lê a cópia guardada por create_or_update
                for item in get_bases_work_acron_id_file_records(
                    journal_id_file.file.path,
                    classic_website,
                    registered=registered,
                ):
                    if item.get("exception"):
                        # falha em registro individual: não impede a
                        # marcação do arquivo como lido
                        exceptions.append(item.get("exception"))
                        continue

                    item["force_update"] = force_update
                    IdFileRecord.create_or_update(
                        user,
                        journal_id_file,
                        **item,
                    )
            except Exception:
                # leitura incompleta: não marca como lido; os registros já
                # carregados (todo=True) podem ser processados
                tb = traceback.format_exc()
                message = str(
                    _("Incomplete reading of acron.id; it will be read again in the next execution")
                )
            else:
                # o arquivo só é marcado como lido se for lido completamente
                journal_id_file.mark_as_read(user)
        else:
            message = str(_("IdFileRecord is already up-to-date with acron.id"))

        journal_id_file_data = journal_id_file.data
        stats = journal_id_file_data.get("stats") or {}

        issue_pids = journal_id_file_data.get("pending_issue_pids") or []

        issue_proc_id_list = list(
            journal_proc.issueproc_set.filter(pid__in=issue_pids).values_list("id", flat=True)
        )

    except FileNotFoundError:
        message = f"File not found: {source_path}"
    except Exception:
        tb = traceback.format_exc()

    detail = {
        "params": params,
        "source_path": source_path,
        "journal_id_file_data": journal_id_file_data,
        "stats": stats,
        "issue_proc_id_list": issue_proc_id_list,
        "exceptions": exceptions,
    }
    if message:
        detail["message"] = message
    if tb:
        detail["traceback"] = tb
    return detail


def get_bases_work_acron_id_file_records(
    source_path, classic_website, registered=None
):
    """
    Com registered (pares PID, data de atualização já registrados), somente
    os itens novos ou atualizados, independentemente da ordem dos registros
    no arquivo (o acron.id concatena arquivos .id) e de leitura
    interrompida. Itens sem data (incompletos) não são lidos.
    item.pid e item.date não dependem da conversão dos registros.
    """
    paths = classic_website.classic_website_paths
    id_file = ClassicIdFile(
        "artigo",
        source_path,
        p_records_base_paths=[paths.bases_work_path, paths.bases_path],
    )
    for item in id_file.items():
        if registered and (not item.date or (item.pid, item.date) in registered):
            continue
        try:
            if item.kind == "document":
                # records: registros do acron.id e, se o artigo não tem
                # registros "p" no acron.id, os de bases-work/artigo/p/<pid>
                # ou bases/artigo/p/<pid>, se existirem
                yield dict(
                    item_type="article",
                    item_pid=item.pid,
                    data=item.records,
                )

            elif item.kind == "issue":
                yield dict(
                    item_type="issue",
                    item_pid=item.pid,
                    data=item.data,
                )

        except Exception as e:
            yield dict(
                item_type="exception",
                item_pid=item.pid,
                exception=str(e)
            )

    # lotes quebrados (ex.: "o" sem "h", "h"... sem "o"): não são documentos;
    # são armazenados separados, para auditoria
    for batch in id_file.broken_batches():
        try:
            yield dict(
                item_type="broken",
                item_pid=(batch.pid or f"MFN{batch.mfn}")[:23],
                data=dict(
                    record_types="".join(t or "" for t in batch.record_types),
                    mfn=batch.mfn,
                    last_mfn=batch.last_mfn,
                    offset=batch.offset,
                    records=batch.main_records,
                ),
            )
        except Exception as e:
            yield dict(
                item_type="exception",
                item_pid=batch.pid,
                exception=str(e)
            )
