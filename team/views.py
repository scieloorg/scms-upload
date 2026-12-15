from django.core.exceptions import ValidationError
from django.http import HttpResponseBadRequest, JsonResponse
from django.views.decorators.http import require_POST
from wagtail.admin.auth import require_admin_access
from wagtailautocomplete import views as autocomplete_views

from core.users.scoped_queryset import get_autocomplete_queryset

DEFAULT_SEARCH_LIMIT = 100


@require_admin_access
@require_POST
def autocomplete_search(request):
    """
    Busca registros no autocomplete do admin respeitando o escopo do usuário
    para modelos de catálogo e seleção de membros de equipe.
    """
    model_label = request.POST.get("type", "")
    queryset = get_autocomplete_queryset(request.user, model_label)
    if queryset is None:
        return autocomplete_views.search(request, public=False)

    search_field = getattr(queryset.model, "autocomplete_search_field", "title")
    term = request.POST.get("query", "")

    try:
        limit = int(request.POST.get("limit", DEFAULT_SEARCH_LIMIT))
        excluded_pks = [pk for pk in request.POST.get("exclude", "").split(",") if pk]
        queryset = queryset.filter(**{f"{search_field}__icontains": term}).exclude(
            pk__in=excluded_pks
        )
        items = [
            autocomplete_views.render_page(item)
            for item in queryset.order_by(search_field)[:limit]
        ]
    except (ValueError, ValidationError):
        return HttpResponseBadRequest()

    return JsonResponse({"items": items})
