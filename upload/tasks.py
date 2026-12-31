import logging
import sys
import traceback

from celery import chord
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from packtools.sps.pid_provider.xml_sps_lib import XMLWithPre
from packtools.sps.validation.xml_structure import StructureValidator

from article.models import Article
from collection.models import Collection, WebSiteConfiguration
from config import celery_app
from issue.models import Issue
from journal.models import Journal
from package.models import SPSPkg
from proc.controller import ensure_issue_data_is_updated, ensure_journal_data_is_updated
from proc.models import JournalProc
from tracker.execution import TaskExecution
from publication.api.issue import sync_issue
from tracker.models import UnexpectedEvent
from upload import choices, flow_checks, publication
from upload.authorization import user_can_republish_packages
from upload.controller import (
    prepare_package_reception,
    receive_package,
    record_reception_failure,
    reject_change_packages,
)
from upload.models import (
    Package,
    PackageZip,
    UploadProcResult,
    ValidationReport,
)
from upload.publication_results import (
    PUBLICATION_ATTEMPT_PREFIX,
    PUBLICATION_FAILED,
    PUBLICATION_PUBLISHED,
    PUBLICATION_RUNNING,
    destination_result,
    publication_error_metadata,
    record_publication_results,
)
from upload.utils import file_utils, package_utils
from upload.validation.xml_data_checker import XMLDataChecker

User = get_user_model()


def _get_user(user_id, username):
    try:
        if user_id:
            return User.objects.get(pk=user_id)
        if username:
            return User.objects.get(username=username)
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "migration.tasks._get_user",
                "user_id": user_id,
                "username": username,
            },
        )


def _get_collections(collection_acron):
    try:
        if collection_acron:
            return Collection.objects.filter(acron=collection_acron).iterator()
        else:
            return Collection.objects.iterator()
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "migration.tasks._get_collections",
                "collection_acron": collection_acron,
            },
        )


# @celery_app.task(name="Validate article change")
# def task_validate_article_change(
#     new_package_file_path, new_package_category, article_id
# ):
#     last_valid_pkg = controller.get_last_package(
#         article_id=article_id,
#         status=choices.PACKAGE_STATUS_PUBLISHED,
#         category=choices.PC_SYSTEM_GENERATED,
#     )
#     last_valid_pkg_file_path = file_utils.get_file_absolute_path(
#         last_valid_pkg.file.name
#     )

#     if new_package_category == choices.PC_UPDATE:
#         task_validate_article_update.apply_async(
#             kwargs={
#                 "new_package_file_path": new_package_file_path,
#                 "last_valid_package_file_path": last_valid_pkg_file_path,
#             }
#         )
#     elif new_package_category == choices.PC_ERRATUM:
#         task_result_ae = task_validate_article_erratum.apply_async(
#             kwargs={"file_path": new_package_file_path}
#         )
#         task_result_cp = task_compare_packages.apply_async(
#             kwargs={
#                 "package1_file_path": new_package_file_path,
#                 "package2_file_path": last_valid_pkg_file_path,
#             }
#         )
#         task_update_article_status_by_validations.apply_async(
#             kwargs={
#                 "task_id_article_erratum": task_result_ae.id,
#                 "task_id_compare_packages": task_result_cp.id,
#                 "article_id": article_id,
#             }
#         )


# @celery_app.task(name="Update article status by validations")
# def task_update_article_status_by_validations(
#     task_id_article_erratum, task_id_compare_packages, article_id
# ):
#     ar_article_erratum = AsyncResult(task_id_article_erratum)
#     ar_compare_packages = AsyncResult(task_id_compare_packages)

#     while not ar_article_erratum.ready() or not ar_compare_packages.ready():
#         ...

#     if ar_article_erratum.result and ar_compare_packages.result:
#         update_article(article_id, status=AS_CHANGE_SUBMITTED)
#         return True

#     return False


# @celery_app.task(name="Validate article update")
# def task_validate_article_update(new_package_file_path, last_valid_package_file_path):
#     new_pkg_xmltree = sps_package.PackageArticle(new_package_file_path).xmltree_article
#     last_valid_pkg_xmltree = sps_package.PackageArticle(
#         last_valid_package_file_path
#     ).xmltree_article

#     return sps_validation_article.are_similar_articles(
#         new_pkg_xmltree, last_valid_pkg_xmltree
#     )


# @celery_app.task(name="Validate article erratum")
# def task_validate_article_erratum(file_path):
#     return sps_package.PackageWithErrata(file_path).is_valid()


# @celery_app.task(name="Compare packages")
# def task_compare_packages(package1_file_path, package2_file_path):
#     pkg1_xmltree = sps_package.PackageWithErrata(package1_file_path).xmltree_article
#     pkg2_xmltree = sps_package.PackageArticle(package2_file_path).xmltree_article

#     return sps_validation_article.are_similar_articles(pkg1_xmltree, pkg2_xmltree)


@celery_app.task(priority=0)
def task_optimise_package(file_path):
    source = file_utils.get_file_absolute_path(file_path)
    target = file_utils.generate_filepath_with_new_extension(source, ".optz", True)
    package_utils.optimise_package(source, target)
    file_utils.unzip(target)

    return target


@celery_app.task(priority=0)
def task_validate_assets(package_id, xml_path, package_files, xml_assets):
    has_errors = False
    package = Package.objects.get(pk=package_id)

    report = ValidationReport.create_or_update(
        package.creator,
        package,
        gettext_noop("Assets Report"),
        choices.VAL_CAT_ASSET,
        True,
    )

    for asset in xml_assets:
        is_present = asset["name"] in package_files
        asset.update({"xml_path": xml_path})

        if not is_present:
            has_errors = True
            report.add_validation_result(
                status=choices.VALIDATION_RESULT_CRITICAL,
                message=f'{asset["name"]} {_("file is mentioned in the XML but not present in the package.")}',
                data=asset,
                subject=asset["name"],
            )

    if not has_errors:
        report.add_validation_result(
            status=choices.VALIDATION_RESULT_SUCCESS,
            message=_("Package has all the expected asset files"),
            data=list(xml_assets),
            subject=_("Assets"),
        )

    report.finish_validations()


@celery_app.task(priority=0)
def task_validate_renditions(package_id, xml_path, package_files, xml_renditions):
    has_errors = False
    package = Package.objects.get(pk=package_id)

    report = ValidationReport.create_or_update(
        package.creator,
        package,
        gettext_noop("Renditions Report"),
        choices.VAL_CAT_RENDITION,
        True,
    )

    for xml_rendition in xml_renditions:
        is_present = xml_rendition["name"] in package_files
        if not is_present:
            has_errors = True
            report.add_validation_result(
                status=choices.VALIDATION_RESULT_FAILURE,
                message=f'{xml_rendition["lang"]} {_("language is mentioned in the XML but its PDF file not present in the package.")}',
                data=xml_rendition,
                subject="{} {}".format(_("Renditions"), xml_rendition["lang"]),
            )

    if not has_errors:
        report.add_validation_result(
            status=choices.VALIDATION_RESULT_SUCCESS,
            message=_("Package has all the expected rendition files"),
            data=list(xml_renditions),
            subject=_("Renditions"),
        )

    report.finish_validations()


@celery_app.task(bind=True, priority=0)
def task_receive_packages(self, user_id, pkg_zip_id, retry_package_id=None):
    user = User.objects.get(pk=user_id)
    packages = []
    try:
        with transaction.atomic():
            if pkg_zip_id:
                pkg_zip = PackageZip.objects.select_for_update().get(pk=pkg_zip_id)
                if retry_package_id:
                    packages = list(pkg_zip.packages.select_for_update().order_by("pk"))
                else:
                    if pkg_zip.packages.exists():
                        return
                    packages = [
                        item["package"]
                        for item in pkg_zip.split(user)
                        if item.get("package")
                    ]
            else:
                packages = list(
                    Package.objects.select_for_update().filter(pk=retry_package_id)
                )

        # Keep the extracted documents available for rejection diagnostics.
        prepare_package_reception(
            user, packages, task_receive_package, retry_package_id
        )
    except ValidationError as error:
        rejected = (
            [package for package in packages if package.pk == retry_package_id]
            if retry_package_id
            else packages
        )
        reject_change_packages(user, rejected, error)
        if retry_package_id:
            attempt = (
                UploadProcResult.objects.filter(
                    proc_id=retry_package_id, name="Try processing"
                )
                .order_by("-pk")
                .first()
            )
            if attempt:
                attempt.finish(
                    user,
                    completed=False,
                    detail={**attempt.detail, "state": "failed"},
                )

    except Exception as error:
        record_reception_failure(
            user,
            (
                [package for package in packages if package.pk == retry_package_id]
                if retry_package_id
                else packages
            ),
            error,
        )
        raise


@celery_app.task(bind=True, priority=0)
def task_receive_package(self, user_id, pkg_id):
    logging.info(f"user_id: {user_id}")
    logging.info(f"pkg_id: {pkg_id}")
    user = User.objects.get(pk=user_id)
    package = Package.objects.get(pk=pkg_id)

    try:
        response = receive_package(user, package)
    except Exception as error:
        record_reception_failure(user, [package], error)
        raise

    logging.info(response)
    if flow_checks.is_reception_accepted(response):
        file_path = package.file.path
        journal_id = response["journal"].id
        issue_id = response["issue"].id
        article_id = package.article and package.article.id or None

        xml_with_pre = package.xml_with_pre
        xml_path = xml_with_pre.filename

        # FIXME para nao usar o otimizado
        optimised_filepath = task_optimise_package(file_path)
        logging.info(optimised_filepath)

        for optimised_xml_with_pre in XMLWithPre.create(path=optimised_filepath):
            package_files = optimised_xml_with_pre.filenames

            validations = [
                task_validate_assets.s(
                    package_id=pkg_id,
                    xml_path=xml_path,
                    package_files=package_files,
                    xml_assets=list(optimised_xml_with_pre.assets),
                ),
                task_validate_renditions.s(
                    package_id=pkg_id,
                    xml_path=xml_path,
                    package_files=package_files,
                    xml_renditions=list(optimised_xml_with_pre.renditions),
                ),
                task_validate_xml_structure.s(
                    file_path=file_path,
                    xml_path=xml_path,
                    package_id=pkg_id,
                    journal_id=journal_id,
                    issue_id=issue_id,
                    article_id=article_id,
                ),
                task_validate_xml_content.s(
                    file_path=file_path,
                    xml_path=xml_path,
                    package_id=pkg_id,
                    journal_id=journal_id,
                    issue_id=issue_id,
                    article_id=article_id,
                ),
            ]
            chord(validations)(task_finish_package_reception.si(pkg_id))


@celery_app.task(priority=0)
def task_finish_package_reception(package_id):
    package = Package.objects.get(pk=package_id)
    package.finish_reception(task_upload_workflow_publish_article)


@celery_app.task(bind=True, priority=0)
def task_validate_xml_structure(
    self, file_path, xml_path, package_id, journal_id, issue_id, article_id
):
    # TODO REFATORAR
    # TODO levar este código para o packtools / XMLWithPre
    package = Package.objects.get(pk=package_id)
    for xml_with_pre in XMLWithPre.create(path=file_path):
        # {'is_valid': True,
        #    'errors_number': 0,
        #    'doctype_validation_result': [],
        #    'dtd_is_valid': True,
        #    'dtd_errors': [],
        #    'style_is_valid': True,
        #    'style_errors': []}

        try:
            sv = StructureValidator(xml_with_pre)
            summary = sv.validate()
        except Exception as exc:
            record_reception_failure(package.creator, [package], exc)
            raise

        report = ValidationReport.create_or_update(
            package.creator,
            package,
            gettext_noop("DTD Report"),
            choices.VAL_CAT_XML_FORMAT,
            True,
        )
        try:
            for item in summary["dtd_errors"]:
                report.add_validation_result(
                    status=choices.VALIDATION_RESULT_CRITICAL,
                    message=item.message,
                    data={
                        "apparent_line": item.line,
                        "message": item.message,
                    },
                    subject=_("XML Structure"),
                )
            if summary["dtd_is_valid"]:
                report.add_validation_result(
                    status=choices.VALIDATION_RESULT_SUCCESS,
                    message=_("No error found"),
                    data=str(summary),
                    subject=_("XML Structure"),
                )
        except Exception as exc:
            logging.exception(f"{exc}: {summary}")
            report.add_validation_result(
                status=choices.VALIDATION_RESULT_CRITICAL,
                message=str(exc),
                data=str(summary),
                subject=_("XML Structure"),
            )

        report.finish_validations()

        report = ValidationReport.create_or_update(
            package.creator,
            package,
            gettext_noop("Style checker Report"),
            choices.VAL_CAT_STYLE,
            True,
        )

        try:
            for item in summary["style_errors"]:
                report.add_validation_result(
                    status=choices.VALIDATION_RESULT_FAILURE,
                    message=item.message,
                    data={
                        "apparent_line": item.line,
                        "label": item.label,
                        "level": item.level,
                    },
                    subject=_("XML Style"),
                )
            if summary["style_is_valid"]:
                report.add_validation_result(
                    status=choices.VALIDATION_RESULT_SUCCESS,
                    message=_("No error found"),
                    data=str(summary),
                    subject=_("XML Style"),
                )
        except Exception as exc:
            logging.exception(f"{exc}: {summary}")
            report.add_validation_result(
                status=choices.VALIDATION_RESULT_CRITICAL,
                message=str(exc),
                data=str(summary),
                subject=_("XML Style"),
            )

        report.finish_validations()


@celery_app.task(bind=True, priority=0)
def task_validate_xml_content(
    self, file_path, xml_path, package_id, journal_id, issue_id, article_id
):
    operation = None
    try:
        logging.info("\ntask_validate_xml_content")
        logging.info(
            (file_path, xml_path, package_id, journal_id, issue_id, article_id)
        )
        package = Package.objects.get(pk=package_id)
        operation = package.start(package.creator, "xml_data_checker")
        if journal_id:
            journal = Journal.objects.get(pk=journal_id)
        else:
            journal = None

        if issue_id:
            issue = Issue.objects.get(pk=issue_id)
        else:
            issue = None

        # parâmetros de validação das coleções do pacote
        params = package.upload_validator.validation_params or {}

        logging.info((issue, journal))

        xml_data_checker = XMLDataChecker(package, journal, issue, params)
        xml_data_checker.validate()
        operation.finish(package.creator, completed=True)
    except Exception as e:
        logging.exception(e)
        exc_type, exc_value, exc_traceback = sys.exc_info()
        if operation:
            operation.finish(
                package.creator,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
            )
            record_reception_failure(package.creator, [package], e)
            raise

        UnexpectedEvent.create(
            exception=e,
            exc_traceback=exc_traceback,
            detail={
                "operation": "upload.tasks.task_validate_xml_content",
                "detail": dict(file_path=file_path, xml_path=xml_path),
            },
        )
        raise


@celery_app.task(bind=True)
def task_upload_workflow_publish_article(
    self,
    user_id,
    username,
    websites,
    article_proc_id=None,
    upload_package_id=None,
    force_journal_publication=None,
    force_issue_publication=None,
    collection_websites=None,
    retry=None,
):
    """
    Tarefa que publica artigos ingressados pelo Upload, em cada coleção do
    pacote, com o XML / SPSPkg / Article da coleção (PackageInCollection)

    collection_websites: sites decididos para cada coleção (acrônimo:
        sites); sem ele, todas as coleções do pacote recebem websites
    retry: nova tentativa, somente nas coleções que não confirmaram a
        publicação (não inicia um novo ciclo de publicação)
    """
    try:
        manager = None
        if not upload_package_id:
            raise ValueError(
                "task_upload_workflow_publish_article requires Upload Package ID"
            )

        user = _get_user(user_id, username)

        # Obter gerenciador e informações do artigo
        manager = Package.objects.get(pk=upload_package_id)
        if manager.status == choices.PACKAGE_STATUS_ARCHIVED:
            return

        article = manager.article
        journal = article.journal
        issue = article.issue

        ensure_journal_data_is_updated(user, journal, force_journal_publication)
        ensure_issue_data_is_updated(user, issue, force_issue_publication)

        items, errors = manager.get_packages_in_collections()
        published_collections = []
        dispatch = []
        for item in items:
            item_websites = flow_checks.get_collection_websites(
                collection_websites, item.collection_acron, websites
            )
            if not item_websites:
                # as regras da coleção não permitem a publicação
                continue
            if not item.article:
                errors.append(
                    ValueError(f"Article was not created for {item.collection_acron}")
                )
                continue
            item.article.create_or_update_article_collections(user)
            dispatch.append((item, item_websites))
            published_collections.append(item.collection_acron)

        if dispatch:
            # a publicação do pacote em cada site é concluída somente quando
            # todas as coleções despachadas confirmam
            manager.record_publication_dispatch(
                user,
                {item.collection_acron: item_websites for item, item_websites in dispatch},
                retry=retry,
            )
        for item, item_websites in dispatch:
            task_publish_article.delay(
                user_id,
                username,
                item_websites,
                article_proc_id=None,
                upload_package_id=upload_package_id,
                collection_id=item.collection.id,
                force_journal_publication=force_journal_publication,
                force_issue_publication=force_issue_publication,
            )

        if errors:
            # o impedimento de uma coleção não impede as demais
            event = UploadProcResult.create(
                user, manager, "Publication blocked in collections"
            )
            event.finish(
                user,
                completed=False,
                detail={
                    "websites": websites,
                    "collections": published_collections,
                    "errors": [str(error) for error in errors],
                },
            )

    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        if manager:
            attempt = UploadProcResult.create(
                user,
                manager,
                f"{PUBLICATION_ATTEMPT_PREFIX} {websites}",
            )
            attempt.finish(
                user,
                completed=False,
                exception=e,
                detail={
                    "state": PUBLICATION_FAILED,
                    "websites": websites,
                },
            )
        UnexpectedEvent.create(
            item=str(manager),
            action="task_upload_workflow_publish_article",
            e=e,
            exc_traceback=exc_traceback,
            detail=dict(
                websites=websites,
            ),
        )


@celery_app.task(bind=True)
def task_publish_article(
    self,
    user_id,
    username,
    websites,
    article_proc_id=None,
    upload_package_id=None,
    collection_id=None,
    force_journal_publication=None,
    force_issue_publication=None,
):
    """
    Tarefa que publica artigos ingressados pelo Upload
    """
    try:
        article = None
        op_main = None
        responses = []
        data = {}

        if not upload_package_id:
            raise ValueError(
                "task_upload_workflow_publish_article requires Upload Package ID"
            )

        user = _get_user(user_id, username)

        # Obter gerenciador e informações do artigo
        manager = Package.objects.get(pk=upload_package_id)
        if manager.status == choices.PACKAGE_STATUS_ARCHIVED:
            return

        op_main = UploadProcResult.create(
            user,
            manager,
            f"{PUBLICATION_ATTEMPT_PREFIX} {websites}",
        )
        op_main.detail = {
            "state": PUBLICATION_RUNNING,
            "websites": websites,
            "collection_id": collection_id,
        }
        op_main.save(update_fields=["detail"])

        collection = Collection.objects.get(pk=collection_id)
        # Article da coleção (PackageInCollection)
        article = publication.get_article_in_collection(manager, collection)

        responses = publication.publish_article_on_collection_websites(
            user,
            manager,
            collection,
            websites,
            force_journal_publication,
            force_issue_publication,
        )

        published = {
            response.get("website")
            for response in responses
            if response.get("published")
        }
        completed = bool(websites) and set(websites).issubset(published)
        data["state"] = PUBLICATION_PUBLISHED if completed else PUBLICATION_FAILED
        data["websites"] = websites
        data["availability"] = article.is_available_on_website(collection)
        data["publication"] = record_publication_results(
            websites, responses, data["availability"]
        )
        logging.info(data)
        op_main.finish(
            user,
            completed=completed,
            exception=None,
            message_type=None,
            message=None,
            exc_traceback=None,
            detail=data,
        )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        if op_main:
            op_main.finish(
                user,
                completed=False,
                exception=e,
                exc_traceback=exc_traceback,
                detail={
                    **data,
                    "state": PUBLICATION_FAILED,
                    "websites": websites,
                    "publication": record_publication_results(
                        websites,
                        responses
                        or [
                            destination_result(purpose, publication_error_metadata(e))
                            for purpose in websites
                        ],
                    ),
                },
            )
        else:
            UnexpectedEvent.create(
                e=e,
                exc_traceback=exc_traceback,
                detail=dict(
                    task="task_upload_workflow_publish_article",
                    item=str(manager),
                    article_proc_id=article_proc_id,
                    upload_package_id=upload_package_id,
                    websites=websites,
                ),
            )


############################################
# AVAILABILITY CHECKS
############################################


@celery_app.task(bind=True)
def task_check_article_webpages(
    self,
    user_id=None,
    username=None,
    article_id=None,
    collection_id=None,
    website_kind=None,
    timeout=None,
    force_update=None,
):
    """
    Cria/atualiza ArticleCollections do artigo e verifica disponibilidade de páginas.

    1. Recupera o Article pelo id.
    2. Garante existência das ArticleCollections via
       ``article.create_or_update_article_collections``.
    3. Delega verificação para ``article.check_availability``, filtrada por
       collection_id e website_kind.
    4. Consulta disponibilidade no site público via
       ``article.available_on_public_website``.

    Versão Upload: sem dependência de ArticleProc.
    """
    try:
        user = _get_user(user_id, username)
        article = Article.objects.select_related("journal").get(id=article_id)
        article.create_or_update_article_collections(user)

        responses = []
        response = article.check_availability(
            user,
            collection_id=collection_id,
            purpose=website_kind,
            timeout=timeout,
            force_update=force_update,
        )
        responses.extend(response)

        logging.info(
            "task_check_article_webpages article=%s responses=%s",
            article_id,
            responses,
        )
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "upload.tasks.task_check_article_webpages",
                "article_id": article_id,
                "collection_id": collection_id,
                "website_kind": website_kind,
            },
        )


@celery_app.task(bind=True)
def task_check_articles_availability(
    self,
    username,
    user_id=None,
    issn_print=None,
    issn_electronic=None,
    issue_folder=None,
    publication_year=None,
    article_pid_v3=None,
    article_id=None,
    collection_acron=None,
    timeout=None,
    force_update=None,
):
    """
    Verificação em lote: busca artigos ingressados pelo Upload por filtros e
    agenda ``task_check_article_webpages`` para cada artigo encontrado.

    Parameters
    ----------
    username / user_id : str / int
        Identificação do usuário executor.
    issn_print / issn_electronic : str, optional
        Filtra por ISSN do periódico (OR lógico entre os dois).
    issue_folder / publication_year : str / int, optional
        Filtra por fascículo ou ano de publicação.
    article_pid_v3 / article_id : str / int, optional
        Filtra por artigo específico.
    collection_acron : str, optional
        Restringe a verificação à coleção indicada.
    timeout : int, optional
        Timeout HTTP em segundos passado para cada verificação.
    force_update : bool, optional
        Se True, re-verifica mesmo páginas já válidas.
    """
    try:
        _get_user(user_id, username)
        article_params = {}
        j_query = Q()

        if article_id:
            article_params["id"] = article_id
        if article_pid_v3:
            article_params["pid_v3"] = article_pid_v3
        if publication_year:
            article_params["issue__publication_year"] = publication_year
        if issue_folder:
            article_params["issue__issue_folder"] = issue_folder

        if collection_acron or issn_electronic or issn_print:
            j_params = {}
            if collection_acron:
                j_params["collection__acron"] = collection_acron
            if issn_print:
                j_query |= Q(journal__official_journal__issn_print=issn_print)
            if issn_electronic:
                j_query |= Q(journal__official_journal__issn_electronic=issn_electronic)
            article_params["journal__id__in"] = (
                JournalProc.objects.filter(j_query, **j_params)
                .values_list("journal__id", flat=True)
                .distinct()
            )

        for article in Article.objects.filter(journal__isnull=False, **article_params):
            task_check_article_webpages.delay(
                user_id=user_id,
                username=username,
                article_id=article.id,
                timeout=timeout,
                force_update=force_update,
            )

    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "upload.tasks.task_check_articles_availability",
                "issn_print": issn_print,
                "issn_electronic": issn_electronic,
                "issue_folder": issue_folder,
                "publication_year": publication_year,
                "article_pid_v3": article_pid_v3,
                "article_id": article_id,
                "collection_acron": collection_acron,
                "timeout": timeout,
                "force_update": force_update,
            },
        )


############################################
# BATCH REPUBLISH
############################################


@celery_app.task(bind=True)
def task_republish_articles(
    self,
    username=None,
    user_id=None,
    issn_print=None,
    issn_electronic=None,
    issue_folder=None,
    publication_year=None,
    article_pid_v3=None,
    article_id=None,
    collection_acron=None,
    timeout=None,
    force_update=None,
    website_kind=None,
    package_ids=None,
):
    """
    Republica artigos em lote a partir dos pacotes com status preview,
    ready-to-preview ou published, eliminando duplicatas e sincronizando fascículos.

    Uma seleção manual é revalidada e publica apenas os pacotes informados.
    Na execução agendada, os filtros identificam os fascículos a processar.
    Para cada fascículo encontrado:
    1. Completa os vínculos legados entre artigos, pacotes e registros de PID.
    2. Agenda task_upload_workflow_publish_article para cada artigo válido restante.
    3. Agenda task_sync_issue por IssueProc, despublicando artigos removidos.
    """
    try:
        user = _get_user(user_id, username)

        statuses = [
            choices.PACKAGE_STATUS_PREVIEW,
            choices.PACKAGE_STATUS_READY_TO_PREVIEW,
            choices.PACKAGE_STATUS_PUBLISHED,
        ]

        pkg_filter = Q(status__in=statuses, issue__isnull=False)

        if publication_year:
            pkg_filter &= Q(article__issue__publication_year=publication_year)
        if issue_folder:
            pkg_filter &= Q(article__issue__issue_folder=issue_folder)

        if issn_print or issn_electronic:
            j_filter = Q()
            if issn_print:
                j_filter |= Q(journal__official_journal__issn_print=issn_print)
            if issn_electronic:
                j_filter |= Q(journal__official_journal__issn_electronic=issn_electronic)
            pkg_filter &= j_filter

        if collection_acron:
            pkg_filter &= Q(journal__journalproc__collection__acron=collection_acron)

        if article_id:
            pkg_filter &= Q(article__id=article_id)
        if article_pid_v3:
            pkg_filter &= Q(article__pid_v3=article_pid_v3)

        if package_ids is not None:
            if not user_can_republish_packages(user, package_ids):
                logging.warning(
                    "Republicação manual ignorada: seleção vazia ou fora do escopo."
                )
                return

            websites = (
                [website_kind]
                if website_kind
                else list(choices.WEBSITE_ENVIRONMENT_LABELS)
            )
            packages = Package.objects.filter(
                pkg_filter, pk__in=package_ids, article__isnull=False
            )
            for package in packages:
                task_upload_workflow_publish_article.delay(
                    user.pk,
                    user.username,
                    websites,
                    upload_package_id=package.pk,
                    collection_websites=package.get_collection_websites(websites),
                )
            return

        issue_ids = (
            Package.objects.filter(pkg_filter)
            .values_list("issue_id", flat=True)
            .distinct()
        )

        for issue_id in issue_ids:
            task_publish_issue_articles.delay(
                issue_id=issue_id,
                username=username,
                user_id=user_id,
                timeout=timeout,
                website_kind=website_kind,
            )

    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "upload.tasks.task_republish_articles",
                "issn_print": issn_print,
                "issn_electronic": issn_electronic,
                "issue_folder": issue_folder,
                "publication_year": publication_year,
                "article_pid_v3": article_pid_v3,
                "article_id": article_id,
                "collection_acron": collection_acron,
                "timeout": timeout,
                "force_update": force_update,
                "website_kind": website_kind,
                "package_ids": package_ids,
            },
        )


@celery_app.task(bind=True)
def task_publish_issue_articles(
    self,
    issue_id,
    username=None,
    user_id=None,
    timeout=None,
    website_kind=None,
):
    try:
        task_params = {
            "task": "upload.tasks.task_publish_issue_articles",
            "user_id": user_id,
            "username": username,
            "issue_id": issue_id,
            "website_kind": website_kind,
        }
        task_exec = TaskExecution(
            name="upload.tasks.task_publish_issue_articles",
            item=issue_id,
            params=task_params,
        )
        user = _get_user(user_id, username)
        issue = Issue.objects.get(id=issue_id)

        task_exec.item = str(issue)

        response = task_exclude_invalid_issue_articles(issue_id, user_id=user.pk, timeout=timeout)
        task_exec.add_event(response)

        websites = set()
        for issue_proc in issue.issueproc_set.all():

            event = issue_proc.start(user, "task_publish_issue_articles__sync_issue")
            sync_issue_response = []
            ws_qs_filter = dict(collection=issue_proc.collection, enabled=True)
            if website_kind:
                ws_qs_filter["purpose"] = website_kind
            for website in WebSiteConfiguration.objects.filter(**ws_qs_filter):
                api_data = website.get_data(content_type="issue")
                ws_purpose = website.purpose
                websites.add(ws_purpose)

                response = sync_issue(issue_proc, api_data)
                sync_issue_response.append(response)
                task_exec.add_event(response)

            event.finish(
                user,
                completed=bool(sync_issue_response),
                exception=None,
                message_type=None,
                message=None,
                exc_traceback=None,
                detail=sync_issue_response,
            )
            task_exec.add_event(sync_issue_response)

        exceptions = []
        events = []
        websites = list(websites) or [website_kind]
        for article in issue.article_set.all():
            try:
                pkg = Package.objects.filter(article=article).order_by("-updated").first()

                task_upload_workflow_publish_article.delay(
                    user_id,
                    username,
                    websites,
                    upload_package_id=pkg.id if pkg else None,
                    # o site público nas coleções em que o artigo já está
                    # publicado ou cujas regras aceitam o pacote
                    collection_websites=(
                        pkg.get_collection_websites(websites) if pkg else None
                    ),
                )
                events.append(f"Scheduled article publication {article} {websites}")
            except Exception as e:
                exceptions.append({"article": str(article), "type": str(type(e)), "msg": str(e)})
        task_exec.add_event(events)
        task_exec.add_event(exceptions)
        task_exec.finish()
    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        task_exec.finish(e, exc_traceback)


############################################
# DUPLICATE / INVALID ARTICLE REMOVAL
############################################


@celery_app.task(bind=True)
def task_exclude_invalid_issue_articles(
    self,
    issue_id,
    username=None,
    user_id=None,
    timeout=None,
):
    """Completa vínculos legados do fascículo sem excluir registros."""
    try:
        user = _get_user(user_id=user_id, username=username)
        issue = Issue.objects.get(pk=issue_id)
        legacy = Article.complete_sps_pkg_ppx(user, issue)
        package_ids = list(set(Article.objects.filter(
            issue=issue, sps_pkg__isnull=False
        ).values_list("sps_pkg_id", flat=True)) | set(Package.objects.filter(
            issue=issue, sps_pkg__isnull=False
        ).values_list("sps_pkg_id", flat=True)))
        identified = SPSPkg.complete_ppx(user, sps_pkg_id_list=package_ids) if package_ids else {
            "success": [], "failures": []
        }
        return [
            {"operation": "Article.complete_sps_pkg_ppx", "response": legacy},
            {"operation": "SPSPkg.complete_ppx", "response": identified},
        ]
    except Exception:
        return {"error": traceback.format_exc()}


@celery_app.task(bind=True)
def task_exclude_invalid_articles(
    self,
    username=None,
    user_id=None,
    journal_id=None,
    issn_print=None,
    issn_electronic=None,
    publication_year=None,
    issue_folder=None,
    collection_acron=None,
    timeout=None,
):
    """
    Orquestra o preenchimento dos vínculos legados para um conjunto de fascículos.

    Filtra fascículos pelos critérios fornecidos e agenda
    ``task_exclude_invalid_issue_articles`` para cada um.

    Parameters
    ----------
    username / user_id : str / int
        Identificação do usuário executor.
    journal_id : int, optional
        Filtra pelo id do periódico.
    issn_print / issn_electronic : str, optional
        Filtra por ISSN do periódico (OR lógico entre os dois, ignorado se
        journal_id for fornecido).
    publication_year / issue_folder : str, optional
        Filtros de fascículo.
    collection_acron : str, optional
        Filtra periódicos pela coleção indicada.
    timeout : int, optional
        Timeout passado para cada tarefa filha.
    """
    try:
        _get_user(user_id, username)
        issue_params = {}

        if publication_year:
            issue_params["publication_year"] = publication_year
        if issue_folder:
            issue_params["issue_folder"] = issue_folder

        if journal_id:
            issue_params["journal__id"] = journal_id
        elif issn_print or issn_electronic or collection_acron:
            j_query = Q()
            if issn_print:
                j_query |= Q(official_journal__issn_print=issn_print)
            if issn_electronic:
                j_query |= Q(official_journal__issn_electronic=issn_electronic)
            if collection_acron:
                j_query &= Q(journalproc__collection__acron=collection_acron)
            issue_params["journal__in"] = Journal.objects.filter(j_query)

        for issue in Issue.objects.filter(**issue_params):
            task_exclude_invalid_issue_articles.delay(
                issue_id=issue.id,
                user_id=user_id,
                username=username,
                timeout=timeout,
            )

    except Exception as e:
        exc_type, exc_value, exc_traceback = sys.exc_info()
        UnexpectedEvent.create(
            e=e,
            exc_traceback=exc_traceback,
            detail={
                "task": "upload.tasks.task_exclude_invalid_articles",
                "journal_id": journal_id,
                "issn_print": issn_print,
                "issn_electronic": issn_electronic,
                "publication_year": publication_year,
                "issue_folder": issue_folder,
                "collection_acron": collection_acron,
            },
        )
