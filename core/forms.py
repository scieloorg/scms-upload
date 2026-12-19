from datetime import datetime

from wagtail.admin.forms import WagtailAdminModelForm

from team.policies.collection import get_editable_collections


class CoreAdminModelForm(WagtailAdminModelForm):
    def save_all(self, user):
        model_with_creator = super().save(commit=False)

        if self.instance.pk is None:
            model_with_creator.creator = user
            model_with_creator.created = datetime.utcnow()
        else:
            model_with_creator.updated_by = user
            model_with_creator.updated = datetime.utcnow()
        self.save()

        return model_with_creator


class CollectionScopedForm(CoreAdminModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        collection = self.fields["collection"]
        action = "change" if self.instance.pk else "add"
        collection.queryset, restricted_to_memberships = get_editable_collections(
            self.for_user, collection.queryset, self._meta.model, action
        )

        if not restricted_to_memberships:
            return

        collection.required = True
        if "journal" in self.fields:
            self.fields["journal"].required = True
