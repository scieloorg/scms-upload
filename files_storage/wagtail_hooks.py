from django.utils.translation import gettext_lazy as _

from core.users.permission_policies import TeamScopedSnippetViewSetMixin
from core.views import CommonControlFieldViewSet
from files_storage.models import MinioConfiguration


class MinioConfigurationViewSet(
    TeamScopedSnippetViewSetMixin,
    CommonControlFieldViewSet,
):
    model = MinioConfiguration
    allow_unscoped_queryset = True
    inspect_view_enabled = True
    inspect_view_fields = ("name", "host", "bucket")
    menu_label = _("MinIO storage")
    menu_icon = "folder"

    list_per_page = 10
    list_display = (
        "name",
        "host",
        "bucket",
    )
    search_fields = (
        "name",
        "host",
        "bucket",
    )
