from functools import partial

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from upload import choices, flow_checks
from upload.flow_checks import PUBLIC, get_publication_retry
from upload.models import Package, UploadProcResult
from upload.permissions import PUBLISH_PACKAGE, REPUBLISH_PACKAGE
from upload.publication_results import (
    PUBLICATION_ATTEMPT_PREFIX,
    PUBLICATION_QUEUED,
    PUBLICATION_UNCONFIRMED,
)
from upload.querysets import get_scoped_package_queryset
from upload.tasks import task_republish_articles, task_upload_workflow_publish_article


@transaction.atomic
def retry_publication(request):
    if not request.user.has_perm(f"upload.{PUBLISH_PACKAGE}"):
        messages.error(request, _("Operation not available"))
        return redirect("wagtailsnippets_upload_package:list")

    package_id = request.POST.get("package_id") or request.GET.get("package_id")
    package = get_object_or_404(
        Package.objects.filter(
            pk__in=get_scoped_package_queryset(request.user, PUBLISH_PACKAGE).values(
                "pk"
            ),
        ).select_for_update(),
        pk=package_id,
    )
    destination = reverse("wagtailsnippets_upload_package:inspect", args=[package.pk])
    if flow_checks.has_blocking_errors(package):
        messages.error(
            request, _("Resolve the blocking errors before retrying publication.")
        )
        return redirect(destination)

    retry = get_publication_retry(package)
    if retry is None:
        messages.error(
            request, _("No failed publication attempt is available to retry.")
        )
        return redirect(destination)

    purpose, situation = retry
    requested_purpose = request.GET.get("purpose")
    if requested_purpose and requested_purpose != purpose:
        messages.error(request, _("The publication destination has changed."))
        return redirect(destination)

    if request.method != "POST":
        return render(
            request,
            "upload/admin/package/confirm_action.html",
            {
                "title": _("Retry publication"),
                "warning": (
                    _(
                        "The previous request may have been received. "
                        "Check the destination before confirming another publication."
                    )
                    if situation["state"] == PUBLICATION_UNCONFIRMED
                    else None
                ),
                "message": (
                    _("Publish this document in Production?")
                    if purpose == PUBLIC
                    else _("Publish this document in QA?")
                ),
                "submit_label": _("Yes"),
                "package": package,
                "cancel_url": destination,
            },
        )

    # somente as coleções que não confirmaram a publicação
    collection_websites = package.get_pending_collection_websites([purpose])
    if package.get_pending_publication_collections(purpose) == set():
        # todas as coleções confirmaram: conclui a publicação do pacote
        package.update_publication_stage(purpose, True)
        messages.success(
            request, _("The publication was confirmed in all the collections.")
        )
        return redirect(destination)

    if (
        purpose == PUBLIC
        and package.critical_errors
        and not any(collection_websites.values())
    ):
        if not package.get_collections_with_current_exceptional_approval():
            reason = _(
                "Retrying publication with critical errors requires a valid "
                "exceptional approval for an eligible collection."
            )
        else:
            reason = _(
                "No pending collection covered by the exceptional approval can be retried."
            )
        messages.error(request, reason)
        return redirect(destination)

    attempt = UploadProcResult.create(
        request.user,
        package,
        f"{PUBLICATION_ATTEMPT_PREFIX} {[purpose]}",
    )
    attempt.detail = {"state": PUBLICATION_QUEUED, "websites": [purpose]}
    attempt.save(update_fields=["detail"])
    transaction.on_commit(
        partial(
            task_upload_workflow_publish_article.apply_async,
            kwargs={
                "user_id": request.user.pk,
                "username": request.user.username,
                "upload_package_id": package.pk,
                "websites": [purpose],
                # o site público somente nas coleções cujas regras permitem
                # ou em que o artigo já está publicado, e nunca de novo na
                # coleção que já confirmou a publicação
                "collection_websites": collection_websites,
                "retry": True,
            },
        )
    )
    messages.success(request, _("Publication retry scheduled."))

    return redirect(destination)


def republish_selected(request):
    """
    Agenda republicação de um conjunto específico de pacotes selecionados na listagem.
    Os IDs dos pacotes chegam via GET (parâmetro package_ids, separados por vírgula)
    na primeira exibição do formulário, e via POST (campo oculto) na confirmação.
    """
    if not request.user.has_perm(f"upload.{REPUBLISH_PACKAGE}"):
        messages.error(request, _("Operation not available"))
        return redirect("wagtailsnippets_upload_package:list")

    if request.method == "POST":
        website_kind = request.POST.get("website_kind") or None
        package_ids_raw = request.POST.get("package_ids", "")
        package_ids = [
            int(pk) for pk in package_ids_raw.split(",") if pk.strip().isdigit()
        ]

        if not package_ids:
            messages.error(request, _("No packages selected."))
            return redirect("wagtailsnippets_upload_package:list")

        scoped_ids = set(
            get_scoped_package_queryset(request.user, REPUBLISH_PACKAGE)
            .filter(pk__in=package_ids)
            .values_list("pk", flat=True)
        )
        if scoped_ids != set(package_ids):
            messages.error(request, _("One or more packages are outside your scope."))
            return redirect("wagtailsnippets_upload_package:list")

        task_republish_articles.delay(
            username=request.user.username,
            user_id=request.user.id,
            website_kind=website_kind,
            package_ids=package_ids,
        )
        messages.success(
            request,
            ngettext(
                "Republication of %(count)d package scheduled for %(website)s website.",
                "Republication of %(count)d packages scheduled for %(website)s website.",
                len(package_ids),
            )
            % {
                "count": len(package_ids),
                "website": choices.WEBSITE_ENVIRONMENT_LABELS.get(website_kind, _("all")),
            },
        )
        return redirect("wagtailsnippets_upload_package:list")

    package_ids_raw = request.GET.get("package_ids", "")
    package_ids = [pk for pk in package_ids_raw.split(",") if pk.strip().isdigit()]

    if not package_ids:
        messages.error(request, _("No packages selected."))
        return redirect("wagtailsnippets_upload_package:list")

    scoped_ids = set(
        get_scoped_package_queryset(request.user, REPUBLISH_PACKAGE)
        .filter(pk__in=package_ids)
        .values_list("pk", flat=True)
    )
    if scoped_ids != {int(pk) for pk in package_ids}:
        messages.error(request, _("One or more packages are outside your scope."))
        return redirect("wagtailsnippets_upload_package:list")

    return render(
        request,
        "upload/admin/package/republish_selected.html",
        {
            "website_kinds": choices.WEBSITE_ENVIRONMENTS,
            "package_ids": ",".join(package_ids),
            "package_count": len(package_ids),
        },
    )
