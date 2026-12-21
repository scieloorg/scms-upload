import logging
import sys

from django.utils.translation import gettext_noop
from packtools.sps.validation import xml_validator as packtools_xml_data_checker
from packtools.sps.validation.xml_node import with_file_lines

from core.utils.reference_index import defer_reference_index_update
from upload.models import XMLError, XMLErrorReport, XMLInfo, XMLInfoReport, choices


CATALOG_FIELDS_BY_VALIDATION = {
    ("journal-meta", "abbrev-journal-title value"): "abbrev_journal_title",
    ("journal-meta", "publisher-name value"): "publisher_name_list",
    ("journal-meta", "nlm-ta value"): "nlm_journal_title",
    ("subject", "registered table of contents section"): "toc_sections",
    ("bibliographic strip", "registered issue"): "issues",
    ("permissions", "license code"): "license_code",
}


class XMLDataChecker:
    def __init__(self, package, journal, issue, params=None):
        self.error_report = None
        self.info_report = None
        self.package = package
        self.user = package.creator
        self.journal = journal
        self.issue = issue
        # linhas contadas desde o início do arquivo (inclui <?xml?> e <!DOCTYPE>):
        # result["line"] e o "Line N:" de result["message"]
        self.xmltree = with_file_lines(package.xml_with_pre)
        journal_params = self._get_journal_params()
        self.params = {**(params or {}), **journal_params}
        self.catalog_journal_data = journal_params.get("journal_data", {})

    def _get_journal_params(self):
        """Monta os parâmetros do Packtools com os dados do periódico cadastrado."""
        if self.journal is None:
            return {}

        try:
            journal_data = {
                "abbrev_journal_title": self.journal.short_title,
                "publisher_name_list": self.journal.publisher_names,
                "toc_sections": self.journal.toc_sections,
                "issues": list(
                    self.journal.issue_set.values("volume", "number", "supplement")
                ),
            }
            if self.journal.nlm_title:
                journal_data["nlm_journal_title"] = self.journal.nlm_title
            if self.journal.license_code:
                journal_data["license_code"] = self.journal.license_code.lower()

            return {
                "doi_required": self.journal.doi_prefix,
                "journal_acron": self.journal.journal_acron,
                "journal_data": journal_data,
            }
        except Exception:
            return {}

    def create_info_report(self):
        self.info_report = XMLInfoReport.create_or_update(
            self.user,
            self.package,
            gettext_noop("XML Info Report"),
            choices.VAL_CAT_XML_CONTENT,
            reset_validations=False,
        )

    def get_catalog_field(self, group, result):
        """
        Retorna a chave consultada quando o valor esperado vem do catálogo.
        Uma regra própria de seções tem precedência sobre os dados do periódico.
        """
        field = CATALOG_FIELDS_BY_VALIDATION.get((group, result.get("title")))
        if not field or not self.catalog_journal_data.get(field):
            return None

        if field == "toc_sections":
            section_rules = self.params.get("article_toc_section_rules") or {}
            if section_rules.get("toc_sections") or "journal_data" in section_rules:
                return None

        return field

    def create_error_report(self, report_name):
        return XMLErrorReport.create_or_update(
            self.user,
            self.package,
            f"{gettext_noop('XML Error Report')}: {report_name}",
            choices.VAL_CAT_XML_CONTENT,
            reset_validations=False,
        )

    def validate(self):
        with defer_reference_index_update(self.package):
            try:
                index = None
                operation = self.package.start(self.user, "xml data validation")
                XMLInfo.objects.filter(report__package=self.package).delete()
                XMLError.objects.filter(report__package=self.package).delete()
                for response in packtools_xml_data_checker.validate_xml_content(
                    self.xmltree, self.params
                ):
                    group = response["group"]
                    results = response["items"]
                    try:
                        for index, result in enumerate(results):
                            if not result:
                                continue
                            self._handle_result(group, result, index)
                    except Exception as exc:
                        exc_type, exc_value, exc_traceback = sys.exc_info()
                        logging.exception(exc)
                        self._handle_exception(
                            {
                                "group": group,
                                "exception": exc,
                                "exc_traceback": exc_traceback,
                            }
                        )

                for error_report in self.package.xml_error_report.all():
                    if error_report.xml_error.count():
                        error_report.finish_validations()
                    else:
                        error_report.delete()

                # devido às tarefas serem executadas concorrentemente,
                # necessário registrar as tarefas finalizadas
                if self.info_report:
                    self.info_report.finish_validations()

                operation.finish(
                    self.user,
                    completed=True,
                    detail={},
                )
                return True
            except Exception as e:
                exc_type, exc_value, exc_traceback = sys.exc_info()
                operation = self.package.start(self.user, f"result {index}")
                detail = {}
                detail.update(result)
                detail["len"] = {k: len(v) for k, v in result.items() if v}
                operation.finish(
                    self.user,
                    completed=False,
                    exception=e,
                    exc_traceback=exc_traceback,
                    detail=detail,
                )

    def _handle_result(self, group, result, index):
        try:
            status_ = result["response"]
            subject = group
            if status_ == "OK":
                if not self.info_report:
                    self.create_info_report()
                report = self.info_report
            else:
                report = self.create_error_report(group or "")
                catalog_field = self.get_catalog_field(group, result)
                if catalog_field:
                    status_ = choices.VALIDATION_RESULT_BLOCKING
                    result = {
                        **result,
                        "expected_value_source": choices.CATALOG_EXPECTED_VALUE_SOURCE,
                        "catalog_field": catalog_field,
                    }

            validation_result = report.ValidationResultClass(
                report=report,
                creator=report.creator,
                status=status_,
                message=result.get("message") or result.get("advice"),
                data=result,
                subject=subject or result.get("subject"),
            )
            attribute = "/".join(
                [item for item in (result.get("item"), result.get("sub_item")) if item]
            )
            validation_result.focus = result.get("title")
            validation_result.attribute = attribute
            validation_result.parent = result.get("parent")
            validation_result.parent_id = result.get("parent_id")
            validation_result.parent_article_type = result.get("parent_article_type")
            validation_result.validation_type = result.get("validation_type") or "xml"

            if status_ != "OK":
                validation_result.advice = result.get("advice")
                validation_result.expected_value = result.get("expected_value")
                validation_result.got_value = result.get("got_value")
                validation_result.reaction = (
                    None if status_ == choices.VALIDATION_RESULT_CRITICAL else choices.ER_REACTION_FIX
                )

            validation_result.save()
            return validation_result
        except Exception as e:
            logging.exception(e)
            exc_type, exc_value, exc_traceback = sys.exc_info()
            operation = self.package.start(self.user, f"result {index}")
            detail = {}
            detail.update(result or {})
            detail["len"] = {k: len(v) for k, v in result.items() if v}
            operation.finish(
                self.user,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
                detail=detail,
            )

    def _handle_exception(self, result):
        group = result.get("group") or "configuration"
        operation = self.package.start(self.user, f"{group} exception")
        operation.finish(
            self.user,
            completed=False,
            exception=result.get("exception"),
            exc_traceback=result.get("exc_traceback"),
        )
