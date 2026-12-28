import logging
from datetime import datetime

from django.db import IntegrityError, models, transaction
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from wagtail.admin.panels import FieldPanel, InlinePanel, ObjectList, TabbedInterface
from wagtail.models import Orderable
from wagtailautocomplete.edit_handlers import AutocompletePanel

from collection.models import Collection, Language
from core.choices import MONTHS
from core.forms import CoreAdminModelForm
from core.models import CommonControlField, HTMLTextModel, TextModel
from institution.models import Institution, InstitutionHistory
from journal import choices
from journal.exceptions import (
    MissionCreateOrUpdateError,
    MissionGetError,
    JournalCurrentCollectionsError,
    JournalHistoryNotFoundError,
)
from journal.forms import OfficialJournalForm
from location.models import Location


class JournalSection(TextModel, CommonControlField):
    parent = ParentalKey(
        "Journal",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="j_sections",
    )
    code = models.CharField(max_length=200, null=True, blank=True)

    class Meta:
        unique_together = [("parent", "language", "code", "text")]
        indexes = [
            models.Index(
                fields=[
                    "text",
                ]
            ),
            models.Index(
                fields=[
                    "code",
                ]
            ),
        ]

    autocomplete_search_field = "text"

    def autocomplete_label(self):
        if self.code:
            return f"{self.code} {self.language} {self.text}"
        return f"{self.parent.title} {self.language} {self.text}"

    @classmethod
    def get(cls, parent, language, code, text):
        try:
            if code:
                return cls.objects.get(parent=parent, language=language, code=code)
            else:
                return cls.objects.get(parent=parent, language=language, text=text)
        except cls.MultipleObjectsReturned:
            if code:
                return cls.objects.filter(
                    parent=parent, language=language, code=code
                ).first()
            else:
                return cls.objects.filter(
                    parent=parent, language=language, text=text
                ).first()

    @classmethod
    def create(cls, user, parent, language, code, text):
        try:
            obj = cls(
                creator=user, parent=parent, language=language, code=code, text=text
            )
            obj.save()
            return obj
        except IntegrityError as e:
            return cls.get(parent=parent, language=language, code=code, text=text)

    @classmethod
    def create_or_update(cls, user, parent, language=None, code=None, text=None):
        if not language:
            data = {
                "parent": str(parent),
                "code": code,
                "text": text,
            }
        try:
            obj = cls.get(parent=parent, language=language, code=code, text=text)
            obj.save()
            return obj
        except cls.DoesNotExist:
            return cls.create(user, parent, language, code=code, text=text)

    @property
    def data(self):
        return {"language": self.language.code2, "code": self.code, "text": self.text}


class OfficialJournal(CommonControlField):
    """
    Class that represent the Official Journal
    """

    title = models.CharField(_("Official Title"), max_length=200, null=True, blank=True)
    title_iso = models.CharField(_("ISO Title"), max_length=100, null=True, blank=True)
    foundation_year = models.CharField(
        _("Foundation Year"), max_length=4, null=True, blank=True
    )
    issn_print = models.CharField(_("ISSN Print"), max_length=9, null=True, blank=True)
    issn_electronic = models.CharField(
        _("ISSN Eletronic"), max_length=9, null=True, blank=True
    )
    issnl = models.CharField(_("ISSNL"), max_length=9, null=True, blank=True)
    previous_journal_title = models.CharField(max_length=500, null=True, blank=True)
    next_journal_title = models.CharField(max_length=500, null=True, blank=True)

    base_form_class = OfficialJournalForm

    autocomplete_search_field = "title"

    def autocomplete_label(self):
        return str(self.title)

    class Meta:
        verbose_name = _("Official Journal")
        verbose_name_plural = _("Official Journals")
        indexes = [
            models.Index(
                fields=[
                    "issn_print",
                ]
            ),
            models.Index(
                fields=[
                    "issn_electronic",
                ]
            ),
            models.Index(
                fields=[
                    "issnl",
                ]
            ),
        ]

    def __unicode__(self):
        return self.title or self.issn_electronic or self.issn_print or ""

    def __str__(self):
        return self.title or self.issn_electronic or self.issn_print or ""

    @property
    def data(self):
        d = {
            "official_journal__title": self.title,
            "official_journal__foundation_year": self.foundation_year,
            "official_journal__issn_print": self.issn_print,
            "official_journal__issn_electronic": self.issn_electronic,
            "official_journal__issnl": self.issnl,
        }
        return d

    @classmethod
    def get(cls, issn_print=None, issn_electronic=None, issnl=None, title=None):
        issns = []
        params = {}
        if issn_electronic:
            issns.append(issn_electronic)
            params["issn_electronic"] = issn_electronic
        if issn_print:
            issns.append(issn_print)
            params["issn_print"] = issn_print
        if issnl:
            issns.append(issnl)
            params["issnl"] = issnl
        if not issns:
            raise ValueError(
                "OfficialJournal.get requires issn_print, issn_electronic, issnl"
            )

        try:
            return cls.objects.get(**params)
        except cls.DoesNotExist:
            pass
        except cls.MultipleObjectsReturned:
            return cls.objects.filter(**params).order_by("-updated").first()

        qs = Q(issnl__in=issns) | Q(issn_electronic__in=issns) | Q(issn_print__in=issns)
        try:
            return cls.objects.get(qs)
        except cls.MultipleObjectsReturned:
            return cls.objects.filter(qs).order_by("-updated").first()

    @classmethod
    def create_or_update(
        cls,
        user,
        issn_print=None,
        issn_electronic=None,
        issnl=None,
        title=None,
        title_iso=None,
        foundation_year=None,
    ):
        try:
            obj = cls.get(issn_print, issn_electronic, issnl)
            obj.updated_by = user
            obj.updated = datetime.utcnow()
        except cls.DoesNotExist:
            obj = cls()
            obj.creator = user

        obj.issnl = issnl or obj.issnl
        obj.title_iso = title_iso or obj.title_iso
        obj.title = title or obj.title
        obj.issn_print = issn_print or obj.issn_print
        obj.issn_electronic = issn_electronic or obj.issn_electronic
        obj.foundation_year = foundation_year or obj.foundation_year
        obj.save()
        return obj

    def add_related_journal(self, previous_journal_title, next_journal_title):
        self.previous_journal_title = previous_journal_title
        self.next_journal_title = next_journal_title
        self.save()


class Journal(CommonControlField, ClusterableModel):
    """
    Journal para site novo
    """

    short_title = models.CharField(
        _("Short Title"), max_length=100, null=True, blank=True
    )
    title = models.CharField(_("Title"), max_length=200, null=True, blank=True)
    journal_acron = models.CharField(
        _("Journal Acronym"), max_length=16, null=True, blank=True
    )
    official_journal = models.ForeignKey(
        "OfficialJournal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    submission_online_url = models.URLField(
        _("Submission online URL"), null=True, blank=True
    )
    subject = models.ManyToManyField(
        "Subject",
        verbose_name=_("Study Areas"),
        blank=True,
    )
    license_code = models.CharField(max_length=16, null=True, blank=True)
    nlm_title = models.CharField(max_length=100, null=True, blank=True)
    doi_prefix = models.CharField(max_length=16, null=True, blank=True)
    logo_url = models.URLField(null=True, blank=True)
    contact_name = models.CharField(max_length=300, null=True, blank=True)
    contact_address = models.CharField(
        _("Address"), max_length=600, null=True, blank=True
    )
    contact_location = models.ForeignKey(
        Location, on_delete=models.SET_NULL, null=True, blank=True
    )
    wos_areas = models.JSONField(null=True, blank=True)
    core_synchronized = models.BooleanField(default=False)

    def __unicode__(self):
        return self.title or self.short_title or str(self.official_journal)

    def __str__(self):
        return self.title or self.short_title or str(self.official_journal)

    base_form_class = OfficialJournalForm

    panels_identification = [
        AutocompletePanel("official_journal"),
        FieldPanel("short_title"),
        FieldPanel("journal_acron"),
        FieldPanel("core_synchronized"),
    ]

    panels_institution = [
        InlinePanel("owner", label=_("Owner")),
        InlinePanel("publisher", label=_("Publisher")),
        InlinePanel("sponsor", label=_("Sponsor")),
    ]

    panels_mission = [
        InlinePanel("mission", label=_("Mission")),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(panels_identification, heading=_("Identification")),
            ObjectList(panels_institution, heading=_("Institutions")),
            ObjectList(panels_mission, heading=_("Mission")),
        ]
    )

    @property
    def issue_count(self):
        return self.issue_set.filter(
            ~Q(number__contains=["spe", "ahead"]),
            supplement__isnull=True,
        ).count()

    @property
    def issn_print(self):
        return self.official_journal.issn_print

    @property
    def issn_electronic(self):
        return self.official_journal.issn_electronic

    @property
    def collections(self):
        return Collection.objects.filter(journalproc__journal=self).distinct()

    @property
    def collections_acron(self):
        return list(
            Collection.objects.filter(journalproc__journal=self)
            .values_list("acron", flat=True)
            .distinct()
            .order_by("acron")
        )

    @property
    def collections_name(self):
        return list(
            Collection.objects.filter(journalproc__journal=self)
            .values_list("name", flat=True)
            .distinct()
            .order_by("name")
        )

    def _get_journal_proc_acrons(self):
        return (
            self.journalproc_set.filter(acron__isnull=False)
            .exclude(acron="")
            .values_list("acron", flat=True)
        )

    def get_acron(self, collection=None):
        """
        Retorna o acrônimo do periódico.

        journal_acron só é preenchido quando o acrônimo é o mesmo em todas
        as coleções (ver update_journal_acron). Caso contrário, o acrônimo
        deve ser obtido de JournalProc, que depende da coleção.
        """
        items = self._get_journal_proc_acrons()
        if collection:
            return items.filter(collection=collection).first() or self.journal_acron
        return self.journal_acron or items.first()

    def update_journal_acron(self, save=True):
        """
        Preenche journal_acron somente se o acrônimo for o mesmo em todas
        as coleções (JournalProc). Se houver acrônimos diferentes,
        deixa journal_acron vazio, forçando a busca em JournalProc.
        """
        acrons = set(self._get_journal_proc_acrons())
        if not acrons:
            return self.journal_acron
        journal_acron = acrons.pop() if len(acrons) == 1 else None
        if journal_acron != self.journal_acron:
            self.journal_acron = journal_acron
            if save:
                self.save(update_fields=["journal_acron"])
        return self.journal_acron

    @property
    def first_letters(self):
        acron = self.get_acron()
        if acron:
            return acron.upper()
        title = self.short_title or (self.official_journal and self.official_journal.title_iso)
        if not title:
            raise ValueError("Journal.first_letters requires short_title or official_journal.title_iso")
        return "".join(
            word[0]
            for word in title.split()
        ).upper()

    @property
    def data(self):
        return dict(
            title=self.title,
            issn_print=self.official_journal.issn_print,
            issn_electronic=self.official_journal.issn_electronic,
            foundation_year=self.official_journal.foundation_year,
            created=self.created.isoformat(),
            updated=self.updated.isoformat(),
        )

    def autocomplete_label(self):
        return self.title or self.official_journal.title

    @staticmethod
    def get_registered(journal_title, issn_electronic, issn_print):
        try:
            return Journal.objects.get(
                official_journal__issn_electronic=issn_electronic,
                official_journal__issn_print=issn_print,
            )
        except Journal.DoesNotExist:
            try:
                # corrige bug por ter troca print por electronic e vice-versa
                return Journal.objects.get(
                    official_journal__issn_electronic=issn_print,
                    official_journal__issn_print=issn_electronic,
                )
            except Journal.MultipleObjectsReturned:
                return Journal.objects.filter(
                    official_journal__issn_electronic=issn_print,
                    official_journal__issn_print=issn_electronic,
                ).order_by("-updated").first()
            except Journal.DoesNotExist:
                issns = set()
                if issn_electronic:
                    issns.add(issn_electronic)
                if issn_print:
                    issns.add(issn_print)
                journal = Journal.objects.filter(
                    Q(official_journal__issn_electronic__in=issns) |
                    Q(official_journal__issn_print__in=issns),
                ).order_by("-updated").first()
                if journal:
                    return journal
                raise Journal.DoesNotExist
        except Journal.MultipleObjectsReturned:
            return (
                Journal.objects.filter(
                    official_journal__issn_electronic=issn_electronic,
                    official_journal__issn_print=issn_print,
                )
                .order_by("-updated")
                .first()
            )

    @staticmethod
    def get_similar_items(journal_title, issn_electronic, issn_print):
        return Journal.objects.filter(
            Q(official_journal__issn_electronic=issn_electronic)
            | Q(official_journal__issn_print=issn_print)
        )

    @classmethod
    def create(
        cls,
        user,
        official_journal=None,
        title=None,
        short_title=None,
        journal_acron=None,
    ):
        try:
            obj = cls()
            obj.creator = user
            obj.official_journal = official_journal
            obj.title = title or obj.title
            obj.short_title = short_title or obj.short_title
            obj.journal_acron = journal_acron
            obj.save()
            return obj
        except IntegrityError:
            return cls.get(official_journal)

    @classmethod
    def get(cls, official_journal):
        if official_journal:
            return cls.objects.get(official_journal=official_journal)
        raise ValueError("Journal.get requires official_journal")

    @classmethod
    def create_or_update(
        cls,
        user,
        official_journal=None,
        title=None,
        short_title=None,
        journal_acron=None,
    ):
        try:
            obj = cls.get(official_journal=official_journal)
            obj.updated_by = user
            obj.updated = datetime.utcnow()
            obj.official_journal = official_journal or obj.official_journal
            obj.title = title or obj.title
            obj.short_title = short_title or obj.short_title
            obj.journal_acron = journal_acron or obj.journal_acron
            obj.save()
            return obj
        except cls.DoesNotExist:
            return cls.create(user, official_journal, title, short_title, journal_acron)

    @property
    def any_issn(self):
        return self.official_journal and (
            self.official_journal.issn_electronic or self.official_journal.issn_print
        )

    @property
    def is_multilingual(self):
        try:
            return len(self.j_sections.all().values("language__code2")) > 1
        except AttributeError:
            # na dúvida, retorna True
            return True

    def add_mission(self, user, lang_code, text):
        return Mission.create_or_update(
            user,
            self,
            language=Language.get(code2=lang_code),
            mission_text=text,
        )

    def add_section(self, user, language, code, text):
        return JournalSection.create_or_update(
            user,
            self,
            language=language,
            code=code,
            text=text,
        )

    def get_section(self, user, obj_lang, code, text):
        """
        Get or create a journal section using the related manager
        """
        try:
            section = self.j_sections.get(
                language=obj_lang,
                text=text,
            )
        except JournalSection.MultipleObjectsReturned as e:
            logging.info(f"duplicated section: {text}")
            section = self.j_sections.filter(
                language=obj_lang,
                text=text,
            ).first()
        except JournalSection.DoesNotExist:
            section = JournalSection.create_or_update(
                user,
                parent=self,
                language=obj_lang,
                text=text,
                code=code,
            )
        return section

    def get_sections_by_titles(self, titles):
        """
        Get sections filtered by titles and return as dict with language code as key

        Args:
            titles: List of section titles to filter by

        Returns:
            dict: {language_code: section_text}
        """
        items = {}
        sections = self.j_sections.select_related("language").filter(text__in=titles)
        for section in sections:
            items[section.language.code2] = section.text
        return items

    @property
    def toc_sections(self):
        """
        Moved from JournalSection.section_titles_by_language()
        Returns sections grouped by language code
        """
        d = {}
        for section in self.j_sections.select_related("language").all():
            language = section.language.code2
            d.setdefault(language, [])
            d[language].append(section.text)
        return d

    def sections(self):
        """
        Moved from JournalSection.sections()
        Generator that yields section data
        """
        sections = self.j_sections.select_related("language").all()
        for section in sections:
            yield section.data

    def sections_by_code(self):
        """
        Moved from JournalSection.sections_by_code()
        Returns sections grouped by code
        """
        items = {}
        for section in self.j_sections.select_related("language").filter(
            code__isnull=False
        ):
            items.setdefault(section.code, [])
            items[section.code].append(section.data)
        return items

    def is_indexed_at(self, database):
        # TODO
        return True

    @property
    def publisher_names(self):
        # TODO verificar se é owner ou publisher ou ambos
        names = []
        # Otimização: usar select_related para evitar queries N+1
        owners = self.owner.select_related("institution").all()
        publishers = self.publisher.select_related("institution").all()

        for item in owners:
            names.append(item.institution.name)
        for item in publishers:
            if item.institution.name not in names:
                names.append(item.institution.name)
        return names

    def add_email(self, email):
        if email:
            return JournalEmail.create_or_update(self, email)

    @property
    def contact_email(self):
        email = []
        for item in self.journal_email.all():
            email.append(item.email)
        return ", ".join(email)

    @property
    def contact(self):
        contact = dict(
            name=self.contact_name,
            address=self.contact_address,
            city=None,
            state=None,
            country=None,
            email=self.contact_email,
        )
        if self.contact_location:
            # Otimização: usar select_related para carregar city, state, country
            cl = self.contact_location
            contact.update(
                dict(
                    city=cl.city and cl.city.name,
                    state=cl.state and cl.state.name,
                    country=cl.country and cl.country.name,
                )
            )
        return contact

    @property
    def subject_areas(self):
        return [item.value for item in self.subject.all()]

    @property
    def is_complete(self):
        if self.missing_fields:
            return False
        if not self.core_synchronized:
            return False
        return True

    @property
    def missing_fields(self):
        """
        Verifica ausência de campos relevantes para o site público
        """
        fields = {
            "title": _("Journal Title"),
            "short_title": _("Short Title"),
            "journal_acron": _("Journal Acronym"),
            "contact_name": _("Contact Name"),
            "contact_address": _("Contact Address"),
            "contact_location": _("Contact Location"),
            "submission_online_url": _("Submission Online URL"),
            "logo_url": _("Logo URL"),
            "license_code": _("License Code"),
            "wos_areas": _("WoS Areas"),
        }
        missing = []
        for field, description in fields.items():
            if field == "journal_acron":
                # journal_acron fica vazio se o acrônimo varia por coleção
                value = self.get_acron()
            else:
                value = getattr(self, field, None)
            if not value or (isinstance(value, str) and not value.strip()):
                missing.append(description)

        # Verificar official_journal
        if self.official_journal:
            if not self.official_journal.issn_electronic and not self.official_journal.issn_print:
                missing.append(_("Electronic ISSN"))
                missing.append(_("Print ISSN"))
            if not self.official_journal.title_iso:
                missing.append(_("ISO Title"))
        else:
            missing.append(_("Official Journal"))

        # Verificar mission
        if not self.mission.exists():
            missing.append(_("mission"))

        # Verificar sponsor
        if not self.sponsor.exists():
            missing.append(_("sponsor"))

        # Verificar owner
        if not self.owner.exists() and not self.publisher.exists():
            missing.append(_("owner"))
            missing.append(_("publisher"))

        # Verificar subject
        if not self.subject.exists():
            missing.append(_("study area"))

        for collection in self.collections:
            if not JournalHistory.objects.filter(
                journal_collection__journal=self,
                journal_collection__collection=collection,
            ).exists():
                missing.append(_("history for {}").format(collection))

        if len(self.collections) == 0:
            missing.append(_("Journal collection"))

        return missing


class JournalEmail(Orderable):
    journal = ParentalKey(
        Journal, on_delete=models.SET_NULL, related_name="journal_email", null=True
    )
    email = models.EmailField()

    class Meta:
        unique_together = [("journal", "email")]

    @classmethod
    def create(
        cls,
        journal=None,
        email=None,
    ):
        try:
            obj = cls()
            obj.journal = journal
            obj.email = email
            obj.save()
            return obj
        except IntegrityError:
            return cls.get(journal, email)

    @classmethod
    def get(cls, journal, email):
        if journal and email:
            return cls.objects.get(journal=journal, email=email)
        raise ValueError(
            f"Journal.get requires email and journal ({dict(journal=journal, email=email)})"
        )

    @classmethod
    def create_or_update(
        cls,
        journal=None,
        email=None,
    ):
        try:
            obj = cls.get(journal, email)
            obj.journal = journal
            obj.email = email
            obj.save()
            return obj
        except cls.DoesNotExist:
            return cls.create(journal, email)


class BaseInstitutionHistory(InstitutionHistory):
    class Meta:
        abstract = True
        unique_together = [("journal", "institution", "initial_date", "final_date")]

    @classmethod
    def get(cls, journal, institution, initial_date=None, final_date=None):
        return cls.objects.get(
            journal=journal,
            institution=institution,
            initial_date=initial_date,
            final_date=final_date,
        )

    @classmethod
    def create(
        cls,
        user,
        journal,
        institution,
        initial_date=None,
        final_date=None,
    ):
        # Institution
        # check if exists the institution
        try:
            obj = cls()
            obj.journal = journal
            obj.institution = institution
            obj.initial_date = initial_date
            obj.final_date = final_date
            obj.creator = user
            obj.save()
            return obj
        except IntegrityError:
            return cls.get(journal, institution, initial_date, final_date)

    @classmethod
    def create_or_update(
        cls,
        user,
        journal,
        institution,
        initial_date=None,
        final_date=None,
    ):
        # Institution
        # check if exists the institution
        try:
            return cls.get(journal, institution, initial_date, final_date)
        except cls.MultipleObjectsReturned:
            cls.objects.filter(
                journal=journal,
                institution=institution,
                initial_date=initial_date,
                final_date=final_date,
            ).delete()
            return cls.create(
                user,
                journal,
                institution,
                initial_date,
                final_date,
            )
        except cls.DoesNotExist:
            return cls.create(
                user,
                journal,
                institution,
                initial_date,
                final_date,
            )


class Owner(Orderable, BaseInstitutionHistory):
    journal = ParentalKey(
        Journal, related_name="owner", null=True, blank=True, on_delete=models.SET_NULL
    )


class Publisher(Orderable, BaseInstitutionHistory):
    journal = ParentalKey(
        Journal,
        related_name="publisher",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )


class Sponsor(Orderable, BaseInstitutionHistory):
    journal = ParentalKey(
        Journal,
        related_name="sponsor",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )


class Mission(CommonControlField, HTMLTextModel):
    journal = ParentalKey(
        Journal, on_delete=models.SET_NULL, related_name="mission", null=True
    )

    class Meta:
        unique_together = [("journal", "language")]
        indexes = [
            models.Index(
                fields=[
                    "journal",
                ]
            ),
        ]

    @classmethod
    def get(
        cls,
        journal,
        language,
    ):
        if journal and language:
            return cls.objects.get(journal=journal, language=language)
        raise MissionGetError("Mission.get requires journal and language parameters")

    @classmethod
    def create(
        cls,
        user,
        journal,
        language,
        mission_text,
    ):
        if user and journal and language and mission_text:
            try:
                obj = cls()
                obj.creator = user
                obj.text = mission_text or obj.text
                obj.language = language or obj.language
                obj.journal = journal or obj.journal
                obj.save()
                return obj
            except IntegrityError:
                return cls.get(journal, language)
        raise MissionCreateOrUpdateError(
            f"Mission.create requires parameters {dict(user=user, journal=journal, language=language, mission_text=mission_text)}"
        )

    @classmethod
    def create_or_update(
        cls,
        user,
        journal,
        language,
        mission_text,
    ):
        try:
            obj = cls.get(journal, language)
            obj.updated_by = user
            obj.text = mission_text or obj.text
            obj.language = language or obj.language
            obj.journal = journal or obj.journal
            obj.save()
            return obj
        except cls.MultipleObjectsReturned:
            cls.objects.filter(journal=journal, language=language).delete()
            return cls.create(user, journal, language, mission_text)
        except cls.DoesNotExist:
            return cls.create(user, journal, language, mission_text)


class JournalCollection(CommonControlField, ClusterableModel):
    journal = ParentalKey(
        Journal,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="journal_collections",
    )
    collection = models.ForeignKey(
        Collection,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )

    base_form_class = CoreAdminModelForm

    panels = [
        InlinePanel("journal_history", label=_("Journal history"))
    ]

    class Meta:
        verbose_name = _("Journal collection")
        verbose_name_plural = _("Journal collections")
        unique_together = [
            (
                "journal",
                "collection",
            )
        ]

    @classmethod
    def get(cls, collection, journal):
        return cls.objects.get(
            journal=journal,
            collection=collection,
        )

    @classmethod
    def create(cls, user, collection, journal):
        try:
            obj = cls()
            obj.journal = journal
            obj.collection = collection
            obj.creator = user
            obj.save()
            return obj
        except IntegrityError:
            return cls.get(collection, journal)

    @classmethod
    def create_or_update(cls, user, collection, journal):
        try:
            return cls.get(collection, journal)
        except cls.DoesNotExist:
            return cls.create(user, collection, journal)

    def __str__(self):
        return f"{self.collection} {self.journal}"

    def last_event(self, date=None):
        """
        Evento mais recente do periódico na coleção (JournalHistory).

        date: data de referência (ex.: data da recepção do pacote); eventos
            posteriores a ela são desconsiderados

        year / month / day são texto: a ordem é numérica (ex.: mês "10"
        depois de "9"); na mesma data, INTERRUPTED prevalece sobre ADMITTED.
        """
        events = list(self.journal_history.all())
        if date:
            limit = (date.year, date.month, date.day)
            events = [item for item in events if _journal_history_date(item) <= limit]
        if not events:
            return None
        return max(events, key=_journal_history_sort_key)

    def is_current(self, date=None):
        """
        Coleção vigente do periódico na data (sem data, todos os eventos): o evento mais
        recente na coleção é a admissão (ADMITTED); periódico com indexação
        interrompida não é vigente.

        Raises:
            JournalHistoryNotFoundError: sem histórico na coleção até a data
        """
        last_event = self.last_event(date)
        if not last_event:
            raise JournalHistoryNotFoundError(self)
        return last_event.event_type == "ADMITTED"

    @classmethod
    def get_current_collections(cls, journal, date=None):
        """
        Coleções vigentes do periódico na data (sem data, todos os eventos), ordenadas pelo
        acrônimo: um pacote recebido uma única vez é publicado em todas elas.

        Todas as coleções são avaliadas; ao final, se a situação de alguma
        não pôde ser identificada (ex.: sem histórico), levanta
        JournalCurrentCollectionsError com as coleções vigentes
        identificadas (current_collections) e os motivos (errors).
        """
        items = (
            cls.objects.filter(journal=journal, collection__isnull=False)
            .select_related("collection")
            .prefetch_related("journal_history")
        )
        current_collections = []
        errors = []
        for item in items:
            try:
                if item.is_current(date):
                    current_collections.append(item.collection)
            except JournalHistoryNotFoundError as e:
                errors.append(e)
        current_collections.sort(key=lambda collection: collection.acron or "")
        if errors:
            raise JournalCurrentCollectionsError(journal, current_collections, errors)
        return current_collections


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _journal_history_date(event):
    return (_to_int(event.year), _to_int(event.month), _to_int(event.day))


def _journal_history_sort_key(event):
    return (*_journal_history_date(event), event.event_type == "INTERRUPTED")


class JournalHistory(CommonControlField):
    journal_collection = ParentalKey(
        JournalCollection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="journal_history",
    )

    year = models.CharField(_("Event year"), max_length=4, null=True, blank=True)
    month = models.CharField(
        _("Event month"),
        max_length=2,
        choices=MONTHS,
        null=True,
        blank=True,
    )
    day = models.CharField(_("Event day"), max_length=2, null=True, blank=True)

    event_type = models.CharField(
        _("Event type"),
        null=True,
        blank=True,
        max_length=16,
        choices=choices.JOURNAL_EVENT_TYPE,
    )
    interruption_reason = models.CharField(
        _("Indexing interruption reason"),
        null=True,
        blank=True,
        max_length=24,
        choices=choices.INDEXING_INTERRUPTION_REASON,
    )

    base_form_class = CoreAdminModelForm

    panels = [
        FieldPanel("year"),
        FieldPanel("month"),
        FieldPanel("day"),
        FieldPanel("event_type"),
        FieldPanel("interruption_reason"),
    ]

    class Meta:
        verbose_name = _("Collection journal event")
        verbose_name_plural = _("Collection journal events")
        unique_together = ("journal_collection", "event_type", "year", "month", "day")
        ordering = ("journal_collection", "-year", "-month", "-day")
        indexes = [
            models.Index(
                fields=[
                    "event_type",
                ]
            ),
        ]

    @classmethod
    def get(
        cls, journal_collection, event_type, year, month, day, interruption_reason=None
    ):
        return cls.objects.get(
            journal_collection=journal_collection,
            event_type=event_type,
            year=year,
            month=month,
            day=day,
        )

    @classmethod
    def create(
        cls,
        user,
        journal_collection,
        event_type,
        year,
        month,
        day,
        interruption_reason=None,
    ):
        try:
            obj = cls()
            obj.journal_collection = journal_collection
            obj.event_type = event_type
            obj.year = year
            obj.month = month
            obj.day = day
            obj.interruption_reason = interruption_reason
            obj.creator = user
            obj.save()
            return obj
        except IntegrityError:
            return cls.get(journal_collection, event_type, year, month, day)

    @classmethod
    def create_or_update(
        cls,
        user,
        journal_collection,
        event_type,
        year,
        month,
        day,
        interruption_reason=None,
    ):
        try:
            obj = cls.get(journal_collection, event_type, year, month, day)
            obj.interruption_reason = interruption_reason
            obj.updated_by = obj.updated_by or user
            obj.save()
            return obj
        except cls.DoesNotExist:
            return cls.create(
                user,
                journal_collection,
                event_type,
                year,
                month,
                day,
                interruption_reason,
            )

    @property
    def data(self):
        d = {
            "event_type": self.event_type,
            "interruption_reason": self.interruption_reason,
            "year": self.year,
            "month": self.month,
            "day": self.day,
            "date": self.date,
        }

        return d

    @property
    def date(self):
        return "-".join(
            (str(i).zfill(2) for i in [self.year, self.month, self.day] if i)
        )

    @property
    def opac_event_type(self):
        if self.event_type == "ADMITTED":
            return "current"
        if "suspended" in self.interruption_reason:
            return "suspended"
        return "inprogress"

    def __str__(self):
        return f"{self.event_type} {self.interruption_reason} {self.year}/{self.month}/{self.day}"


class Subject(CommonControlField):
    code = models.CharField(max_length=36, null=True, blank=True)
    value = models.CharField(max_length=100, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["code"], name="unique_subject_code"),
        ]

    def __str__(self):
        return f"{self.value}"

    @classmethod
    def load(cls, user):
        if not cls.objects.exists():
            for item in choices.STUDY_AREA:
                code, _ = item
                cls.create_or_update(
                    code=code,
                    user=user,
                )

    @classmethod
    def get(cls, code):
        if not code:
            raise ValueError("Subject.get requires code parameter")
        return cls.objects.get(code=code)

    @classmethod
    def create_or_update(
        cls,
        user,
        code,
    ):
        value = dict(choices.STUDY_AREA).get(code)
        try:
            obj = cls.get(code=code)
        except cls.DoesNotExist:
            try:
                with transaction.atomic():
                    return cls.objects.create(creator=user, code=code, value=value)
            except IntegrityError:
                # criado por outra tarefa, ex.: periódicos migrados ao mesmo tempo
                obj = cls.get(code=code)

        obj.value = value or obj.value
        obj.updated_by = user
        obj.save()
        return obj
