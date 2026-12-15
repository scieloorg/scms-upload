from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _
from pid_provider.models import PidProviderSetting
from upload.models import UploadSetting

CHANGE_UPLOAD_SETTINGS = "upload.change_uploadsetting"


def settings_summary(request):
    if request.user.has_perm(CHANGE_UPLOAD_SETTINGS):
        return redirect("wagtailsettings:edit", "upload", "uploadsetting")

    values = []
    if request.user.has_perm("upload.view_uploadsetting"):
        setting = UploadSetting.objects.first() or UploadSetting()
        values.append(
            (
                setting._meta.get_field("multicollection_release").verbose_name,
                setting.get_multicollection_release_display(),
            )
        )
    if request.user.has_perm("pid_provider.view_pidprovidersetting"):
        setting = PidProviderSetting.objects.first() or PidProviderSetting()
        values.append(
            (
                setting._meta.get_field("record_all_registration_events").verbose_name,
                _("Yes") if setting.record_all_registration_events else _("No"),
            )
        )
    if not values:
        raise PermissionDenied
    return render(request, "wagtailadmin/settings_summary.html", {"values": values})
