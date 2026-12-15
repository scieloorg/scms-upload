from django.apps import apps

from team.permissions import get_model_permission_code

PID_CONFIGURATION_MODELS = ("pidprovidersetting", "pidproviderconfig")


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
