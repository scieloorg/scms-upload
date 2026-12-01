from django.utils.translation import gettext_lazy as _

from core.users.permission_policies import SuperuserOnlySnippetViewSetMixin
from core.views import CommonControlFieldViewSet
from files_storage.models import MinioConfiguration


class MinioConfigurationViewSet(
    SuperuserOnlySnippetViewSetMixin,
    CommonControlFieldViewSet,
):
    model = MinioConfiguration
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
