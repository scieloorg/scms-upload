from django.core.paginator import Paginator
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from wagtail.admin.ui.tables import Column, Table
from wagtail.snippets.views.snippets import IndexView

from pid_provider.duplicates import (
    MAX_RECORDS,
    TooManyRecordsError,
    find_duplicates,
    load_records,
)

MATCHED_LABELS = {
    "fpage": _("First page"),
    "elocation_id": _("Elocation ID"),
    "doi": _("DOI"),
    "titles": _("Title"),
    "authors": _("Authors"),
    "collab": _("Institutional author"),
    "related_documents": _("Related documents"),
    "body": _("Body text"),
}


class DocumentColumn(Column):
    """Título e autores."""

    cell_template_name = "pid_provider/includes/document_cell.html"


class LocationColumn(Column):
    """Página inicial, elocation-id e DOI."""

    cell_template_name = "pid_provider/includes/location_cell.html"


class DuplicatedRecordsTable(Table):
    """Tabela da listagem com um título antes de cada grupo de registros."""

    template_name = "pid_provider/duplicated_records_table.html"


class PidProviderXMLIndexView(IndexView):
    """
    Listagem dos registros de PID. Com o filtro "registros duplicados", mostra,
    lado a lado, os que parecem ser do mesmo artigo, entre os encontrados pelos
    demais filtros e pela busca. A seleção em lote é a mesma nos dois casos.
    """

    groups_per_page = 20
    duplicated_groups = ()
    has_too_many_records = False

    @cached_property
    def show_duplicates(self):
        return self.filters.show_duplicates

    @cached_property
    def columns(self):
        columns = super().columns
        if not self.show_duplicates:
            return columns
        # a ordem é a dos grupos
        for column in columns:
            column.sort_key = None
        # depois da caixa de seleção e do nome do pacote
        return [
            *columns[:2],
            DocumentColumn("document", label=_("Document")),
            LocationColumn("location", label=_("Location in the issue")),
            *columns[2:],
        ]

    def get_queryset(self):
        queryset = super().get_queryset()
        if not self.show_duplicates:
            return queryset
        records = self.get_base_queryset()
        try:
            self.duplicated_groups = find_duplicates(queryset, records)
        except TooManyRecordsError:
            self.has_too_many_records = True
        return records.filter(
            pk__in=[pk for group in self.duplicated_groups for pk in group.ids]
        )

    def paginate_queryset(self, queryset, page_size):
        """Pagina por grupo, para não separar os registros de um artigo."""
        if not self.show_duplicates:
            return super().paginate_queryset(queryset, page_size)
        paginator = Paginator(self.duplicated_groups, self.groups_per_page)
        page = paginator.get_page(self.request.GET.get(self.page_kwarg))
        for group in page.object_list:
            group.matched_labels = [
                label for name, label in MATCHED_LABELS.items() if name in group.matched
            ]
        records = load_records(page.object_list, queryset)
        return paginator, page, records, page.has_other_pages()

    def get_table(self, object_list):
        if not self.show_duplicates:
            return super().get_table(object_list)
        return DuplicatedRecordsTable(
            self.columns, object_list, **self.get_table_kwargs()
        )

    @cached_property
    def no_results_message(self):
        if self.has_too_many_records:
            return _(
                "There are more than %(max)d records to compare. Please add a "
                "filter, such as the journal acronym or the ISSN, and try again."
            ) % {"max": MAX_RECORDS}
        if self.show_duplicates:
            return _("No duplicated records were found.")
        return super().no_results_message
