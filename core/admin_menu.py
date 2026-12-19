from wagtail.admin.menu import Menu, SubmenuMenuItem
from wagtail.snippets.views.snippets import SnippetViewSetGroup


class SectionMenu(Menu):
    def render_component(self, request):
        components = []
        items = sorted(
            self.menu_items_for_request(request), key=lambda item: item.order
        )
        for item in items:
            if not isinstance(item, SubmenuMenuItem):
                components.append(item.render_component(request))
                continue

            section = item.menu.render_component(request)
            for index, component in enumerate(section):
                component.name = f"{item.name}-{component.name}"
                component.attrs = {
                    **component.attrs,
                    "aria-label": f"{item.label}: {component.label}",
                }
                if index == 0:
                    component.classname += " sidebar-menu-section"
                    component.attrs["data-menu-section"] = str(item.label)
                components.append(component)

        return components


class SectionedSnippetViewSetGroup(SnippetViewSetGroup):
    menu_class = SectionMenu

    def get_menu_item(self, order=None):
        item = super().get_menu_item(order=order)
        item.menu = self.menu_class(items=item.menu.initial_menu_items)
        return item
