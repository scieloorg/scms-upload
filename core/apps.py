from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.utils.reference_index import serialize_reference_index_updates

        serialize_reference_index_updates()
