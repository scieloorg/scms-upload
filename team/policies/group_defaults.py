from django.apps import apps

from team.permissions import (
    COLLECTION_SCOPE,
    COMPANY_SCOPE,
    JOURNAL_SCOPE,
    MANAGE_TEAMS,
    get_model_permission_code,
)

ADD_AND_CHANGE = ("add", "change")
MANAGE = ("view", *ADD_AND_CHANGE)
PID_CONFIGURATION_MODELS = ("pidprovidersetting", "pidproviderconfig")
PROCESSING_APPS = (
    "migration",
    "package",
    "proc",
    "htmlxml",
    "publication",
    "doi",
    "researcher",
    "institution",
    "location",
)
OPERATIONS_APPS = ("django_celery_beat", "tracker", "pid_provider")


def get_team_group_defaults(permissions):
    """
    Mapeia cada nome de grupo criado por team.0005 para a dupla
    (nome final, conjunto de códigos de permissão).
    """
    common = _get_common_team_permission_codes()
    editorial = common | {
        "team.view_journalmembership",
        "upload.access_packages",
        "upload.request_correction",
        "article.request_article_change",
    }
    collection = editorial | _get_extra_collection_team_permission_codes(permissions)
    journal = editorial | {f"team.{JOURNAL_SCOPE}"}
    company = common | {f"team.{COMPANY_SCOPE}"}

    return {
        "COLLECTION_TEAM_MEMBER": ("Membros de coleção", collection),
        "COLLECTION_TEAM_ADMIN": (
            "Gestores de coleção",
            collection | _get_extra_collection_manager_permission_codes(permissions),
        ),
        "JOURNAL_TEAM_MEMBER": ("Membros de periódico", journal),
        "JOURNAL_TEAM_ADMIN": (
            "Gestores de periódico",
            journal
            | _get_model_action_codes(
                "team",
                "journalmembership",
                "journalcompanycontract",
                actions=ADD_AND_CHANGE,
            ),
        ),
        "COMPANY_MEMBER": ("Membros de empresa", company),
        "COMPANY_TEAM_ADMIN": (
            "Gestores de empresa",
            company
            | _get_model_action_codes(
                "team", "companymembership", actions=ADD_AND_CHANGE
            ),
        ),
    }


def get_instance_admin_permission_codes():
    """
    Retorna os códigos de permissão padrão do grupo Administradores.
    """
    return {
        "wagtailadmin.access_admin",
        f"team.{MANAGE_TEAMS}",
        *_get_model_action_codes("auth", "group", actions=(*MANAGE, "delete")),
        *_get_model_action_codes("users", "user", actions=MANAGE),
        *_get_model_action_codes(
            "team",
            "collectionmembership",
            "journalmembership",
            "companymembership",
            "company",
            "journalcompanycontract",
            actions=MANAGE,
        ),
        *_get_model_action_codes("collection", "websiteconfiguration", actions=MANAGE),
        *_get_model_action_codes("files_storage", "minioconfiguration", actions=MANAGE),
        *_get_model_action_codes("upload", "uploadsetting", actions=MANAGE),
        *_get_model_action_codes(
            "pid_provider", "pidprovidersetting", "pidproviderconfig", actions=MANAGE
        ),
    }


def _get_common_team_permission_codes():
    """
    Retorna os códigos de permissão comuns às equipes de coleção,
    periódico e empresa.
    """
    return {
        "wagtailadmin.access_admin",
        "collection.view_collection",
        "upload.finish_deposit",
        "upload.assign_package",
        *_get_model_action_codes("journal", "journal", "journalcollection"),
        *_get_model_action_codes("issue", "issue", "toc"),
        *_get_model_action_codes("article", "article", "articlewebpage"),
        *_get_model_action_codes(
            "team", "company", "companymembership", "journalcompanycontract"
        ),
        *_get_model_action_codes(
            "upload", "package", "packagezip", actions=("view", "add")
        ),
        *_get_model_action_codes(
            "upload", "pkgvalidationresult", "xmlerror", "uploadvalidator"
        ),
        *_get_model_action_codes(
            "upload",
            "validationreport",
            "xmlerrorreport",
            "xmlinforeport",
            "qapackage",
            "readytopublishpackage",
            actions=("view", "change"),
        ),
    }


def _get_extra_collection_team_permission_codes(permissions):
    """
    Retorna os códigos acrescentados à base editorial de todos os
    integrantes das equipes de coleção.
    """
    return {
        f"team.{COLLECTION_SCOPE}",
        "upload.publish_package",
        "upload.republish_package",
        "article.add_requestarticlechange",
        "team.view_collectionmembership",
        "collection.view_websiteconfiguration",
        "files_storage.view_minioconfiguration",
        "pid_provider.view_pidprovidersetting",
        "pid_provider.view_pidproviderconfig",
        "upload.view_uploadsetting",
        *_get_app_action_codes(permissions, PROCESSING_APPS),
    }


def _get_extra_collection_manager_permission_codes(permissions):
    """
    Retorna os códigos acrescentados ao perfil de membro de coleção
    para formar o perfil de gestor de coleção.
    """
    return {
        *_get_model_action_codes(
            "team",
            "collectionmembership",
            "journalmembership",
            "companymembership",
            "company",
            actions=ADD_AND_CHANGE,
        ),
        *_get_model_action_codes(
            "collection", "websiteconfiguration", actions=ADD_AND_CHANGE
        ),
        *_get_model_action_codes(
            "journal", "journalcollection", actions=ADD_AND_CHANGE
        ),
        *_get_model_action_codes("issue", "toc", actions=ADD_AND_CHANGE),
        *_get_model_action_codes(
            "upload", "uploadvalidator", actions=(*ADD_AND_CHANGE, "delete")
        ),
        *_get_model_action_codes(
            "upload", "package", "packagezip", actions=("change",)
        ),
        *_get_model_action_codes(
            "upload", "validationreport", "xmlinforeport", actions=("add",)
        ),
        *_get_app_action_codes(permissions, OPERATIONS_APPS),
    }


def _get_model_action_codes(app_label, *model_names, actions=("view",)):
    """
    Monta os códigos Django das ações solicitadas para os modelos do app.
    """
    models = [apps.get_model(app_label, name) for name in model_names]

    return {
        get_model_permission_code(model, action)
        for model in models
        for action in actions
    }


def _get_app_action_codes(permissions, app_labels):
    """
    Seleciona os códigos de leitura, criação e edição dos apps informados.
    As configurações de PID são tratadas pelas concessões explícitas.
    """
    return {
        code
        for code, permission in permissions.items()
        if permission.content_type.app_label in app_labels
        and permission.codename.startswith(("add_", "view_", "change_"))
        and permission.content_type.model not in PID_CONFIGURATION_MODELS
    }
