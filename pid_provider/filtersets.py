import django_filters
from django import forms
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from wagtail.admin.filters import WagtailFilterSet

from pid_provider.models import PidProviderXML


class PidProviderXMLFilterSet(WagtailFilterSet):
    """
    Filtros para localizar registros pelos dados do documento, sem depender
    de conhecer o pid v3.
    """

    # a busca dos duplicados é feita por PidProviderXMLIndexView, depois de todos
    # os filtros e da busca por palavras
    duplicates = django_filters.ChoiceFilter(
        label=_("Duplicated records"),
        method="keep_queryset",
        choices=[("yes", _("Show only records that seem to be the same article"))],
        empty_label=_("Show all"),
        widget=forms.RadioSelect,
    )
    journal_acron = django_filters.CharFilter(
        label=_("Journal acronym"), method="filter_journal_acron"
    )
    volume = django_filters.CharFilter(label=_("Volume"), lookup_expr="iexact")
    number = django_filters.CharFilter(label=_("Number"), lookup_expr="iexact")
    suppl = django_filters.CharFilter(label=_("Supplement"), lookup_expr="iexact")
    pkg_name = django_filters.CharFilter(
        label=_("Part of the package name"), method="filter_pkg_name"
    )
    issn = django_filters.CharFilter(label="ISSN", method="filter_issn")
    pid_v2 = django_filters.CharFilter(
        label=_("Part of the PID v2"), method="filter_pid_v2"
    )

    class Meta:
        model = PidProviderXML
        fields = {
            "collections": ["exact"],
            "pub_year": ["exact", "gte", "lte"],
            "created": ["date__gte", "date__lte"],
            "proc_status": ["exact"],
            "other_pid_count": ["exact", "gte", "lte"],
            "registered_in_core": ["exact"],
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.form.order_fields(
            ["duplicates", "journal_acron", "volume", "number", "suppl", "pkg_name"]
        )

    @property
    def show_duplicates(self):
        return self.is_valid() and bool(self.form.cleaned_data["duplicates"])

    def keep_queryset(self, queryset, name, value):
        return queryset

    def filter_journal_acron(self, queryset, name, value):
        """
        O acrônimo está em CollectionPidV2 e, para os registros anteriores a
        ele, só no nome do pacote (ISSN-acrônimo-volume-número-...).
        """
        acron = value.strip()
        in_collection = PidProviderXML.objects.filter(
            collection_pids_v2__journal_acron__iexact=acron
        ).values("pk")
        return queryset.filter(
            Q(pk__in=in_collection) | Q(pkg_name__icontains=f"-{acron}-")
        )

    def filter_pkg_name(self, queryset, name, value):
        """Todas as partes, em qualquer posição (ex.: "pusp 20 03")."""
        for part in value.split():
            queryset = queryset.filter(pkg_name__icontains=part)
        return queryset

    def filter_issn(self, queryset, name, value):
        issn = value.strip()
        return queryset.filter(
            Q(issn_print__iexact=issn) | Q(issn_electronic__iexact=issn)
        )

    def filter_pid_v2(self, queryset, name, value):
        """O principal e os das demais coleções do documento."""
        pid_v2 = value.strip()
        in_collection = PidProviderXML.objects.filter(
            collection_pids_v2__pid_v2__icontains=pid_v2
        ).values("pk")
        return queryset.filter(Q(pk__in=in_collection) | Q(v2__icontains=pid_v2))
