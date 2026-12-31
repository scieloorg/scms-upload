from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from wagtail.admin.panels import FieldPanel
from wagtailautocomplete.edit_handlers import AutocompletePanel

from collection.models import Collection
from core.models import CommonControlField, VisualIdentityMixin
from team.permissions import (
    COLLECTION_SCOPE,
    COMPANY_SCOPE,
    JOURNAL_SCOPE,
    MANAGE_TEAMS,
)

User = get_user_model()


class Membership(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    is_active = models.BooleanField(default=True)

    class Meta:
        abstract = True

    def autocomplete_label(self):
        return str(self)


class Company(VisualIdentityMixin, CommonControlField):
    name = models.CharField(_("Company Name"), max_length=255, unique=True)
    description = models.TextField(_("Description"), blank=True, null=True)
    personal_contact = models.CharField(
        _("Personal Contact"), max_length=30, blank=True, null=True
    )
    contact_email = models.EmailField(_("Contact Email"), blank=True, null=True)
    contact_phone = models.CharField(
        _("Contact Phone"), max_length=50, blank=True, null=True
    )
    certified_since = models.DateField(_("Certified Since"), blank=True, null=True)
    is_active = models.BooleanField(_("Active"), default=True)

    class Meta:
        permissions = [(MANAGE_TEAMS, _("Manage teams across the instance"))]
        verbose_name = _("Company")
        verbose_name_plural = _("Companies")
        indexes = [
            models.Index(fields=["name"]),
            models.Index(fields=["is_active"]),
        ]

    panels = [
        FieldPanel("name"),
        FieldPanel("description"),
        FieldPanel("url"),
        FieldPanel("logo"),
        FieldPanel("personal_contact"),
        FieldPanel("contact_email"),
        FieldPanel("contact_phone"),
        FieldPanel("certified_since"),
        FieldPanel("is_active"),
    ]

    def __str__(self):
        return self.name

    autocomplete_search_field = "name"

    def autocomplete_label(self):
        return self.name


class CollectionMembership(Membership):
    institution_field = "collection"
    collection = models.ForeignKey(
        Collection, on_delete=models.CASCADE, related_name="memberships"
    )

    panels = [
        AutocompletePanel("collection"),
        AutocompletePanel("user"),
        FieldPanel("is_active"),
    ]

    class Meta:
        verbose_name = _("Collection Team Member")
        unique_together = ("user", "collection")
        permissions = [
            (COLLECTION_SCOPE, _("Use permissions within the collection team scope"))
        ]

    def __str__(self):
        return f"{self.user} - {self.collection}"


class JournalMembership(Membership):
    institution_field = "journal"
    journal = models.ForeignKey(
        "journal.Journal", on_delete=models.CASCADE, related_name="memberships"
    )

    panels = [
        AutocompletePanel("journal"),
        AutocompletePanel("user"),
        FieldPanel("is_active"),
    ]

    class Meta:
        verbose_name = _("Journal Team Member")
        unique_together = ("user", "journal")
        permissions = [
            (JOURNAL_SCOPE, _("Use permissions within the journal team scope"))
        ]

    def __str__(self):
        return f"{self.user} - {self.journal}"


class CompanyMembership(Membership):
    institution_field = "company"
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="memberships"
    )

    panels = [
        AutocompletePanel("company"),
        AutocompletePanel("user"),
        FieldPanel("is_active"),
    ]

    class Meta:
        verbose_name = _("Company Team Member")
        unique_together = ("user", "company")
        permissions = [
            (COMPANY_SCOPE, _("Use permissions within the company team scope"))
        ]

    def __str__(self):
        return f"{self.user} - {self.company}"


class JournalCompanyContract(CommonControlField):
    institution_field = "journal"
    journal = models.ForeignKey(
        "journal.Journal",
        on_delete=models.CASCADE,
        related_name="company_contracts",
        verbose_name=_("Journal"),
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="journal_contracts",
        verbose_name=_("Company"),
    )
    is_active = models.BooleanField(_("Active"), default=True)
    start_date = models.DateField(_("Start Date"), null=True, blank=True)
    end_date = models.DateField(_("End Date"), null=True, blank=True)
    notes = models.TextField(_("Notes"), blank=True, null=True)

    class Meta:
        verbose_name = _("Journal-Company Contract")
        verbose_name_plural = _("Journal-Company Contracts")
        unique_together = ("journal", "company")
        indexes = [
            models.Index(fields=["journal", "is_active"]),
            models.Index(fields=["company", "is_active"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(start_date__isnull=True)
                    | Q(end_date__isnull=True)
                    | Q(start_date__lte=models.F("end_date"))
                ),
                name="team_contract_valid_date_range",
            )
        ]

    panels = [
        AutocompletePanel("journal"),
        AutocompletePanel("company"),
        FieldPanel("is_active"),
        FieldPanel("start_date"),
        FieldPanel("end_date"),
        FieldPanel("notes"),
    ]

    def __str__(self):
        status = "Active" if self.is_active else "Inactive"
        return f"{self.journal} - {self.company} ({status})"

    def clean(self):
        super().clean()
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValidationError(
                {"end_date": _("End date must be on or after start date.")}
            )
