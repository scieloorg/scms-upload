from django.apps import apps

from team.permissions import (
    COLLECTION_SCOPE,
    get_model_permission_code,
)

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
