import inspect
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from collection.models import Collection
from proc.task_launcher import FIELDS, PARENT_TASKS
from tracker.launcher.registry import SIGNATURE_ONLY_PARAMS, get_task
from tracker.models import TaskTracker

User = get_user_model()


class ParentTaskRegistryTest(TestCase):
    def test_registry_matches_task_signatures(self):
        """
        Todo parâmetro da task está no formulário ou em ``hidden_params``
        (exceto usuário e continuação), e o formulário não tem campo que a
        task não aceite.
        """
        for parent_task in PARENT_TASKS:
            with self.subTest(task=parent_task.key):
                signature = inspect.signature(parent_task.task.run)
                params = set(signature.parameters) - set(SIGNATURE_ONLY_PARAMS) - {"self"}
                fields = set(parent_task.field_names)
                hidden = set(parent_task.hidden_params)
                self.assertFalse(fields & hidden, "campo também está em hidden_params")
                self.assertEqual(fields | hidden, params)
                self.assertTrue(fields <= set(FIELDS))
                self.assertEqual(len(parent_task.field_names), len(fields), "campo repetido")

    def test_keys_are_unique(self):
        keys = [t.key for t in PARENT_TASKS]
        self.assertEqual(len(keys), len(set(keys)))

    def test_all_are_registered(self):
        for parent_task in PARENT_TASKS:
            self.assertIs(get_task(parent_task.key), parent_task)

    def test_tracker_names_are_recorded_by_proc_tasks(self):
        import proc.tasks

        # registrados com name="..." ou, nas tarefas retomáveis, com o nome
        # da própria task (ver tracker.execution.resumable.start_resumable)
        source = inspect.getsource(proc.tasks)
        for parent_task in PARENT_TASKS:
            for name in parent_task.tracker_names:
                with self.subTest(name=name):
                    task = getattr(proc.tasks, name.rsplit(".", 1)[-1], None)
                    self.assertTrue(
                        f'name="{name}"' in source
                        or (task is not None and task.name == name)
                    )


class ParentTaskFormTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="admin", email="a@example.com", password="x"
        )
        Collection.get_or_create(acron="scl", name="SciELO Brasil", user=self.user)

    def test_empty_form_gives_task_defaults(self):
        for parent_task in PARENT_TASKS:
            with self.subTest(task=parent_task.key):
                data = {"generate_problem_report": "on"}
                form = parent_task.build_form(data=data)
                self.assertTrue(form.is_valid(), form.errors)
                kwargs = form.task_kwargs()
                defaults = {
                    name: p.default
                    for name, p in inspect.signature(parent_task.task.run).parameters.items()
                    if name in kwargs
                }
                # campos vazios equivalem aos valores padrão da task
                # (None/False são equivalentes para as opções booleanas)
                for name, value in kwargs.items():
                    self.assertEqual(bool(value), bool(defaults[name]), name)

    def test_articles_form_kwargs(self):
        form = get_task("migrate_and_publish_articles").build_form(
            data={
                "collection_acron_list": ["scl"],
                "journal_acron_list": "rsp; bjmbr, rsp",
                "publication_year": " 2020 ",
                "issue_folder": "v10n2",
                "status": ["TODO", "BLOCKED"],
                "force_update": "on",
                "delete_article_which_is_duplicated": "on",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        kwargs = form.task_kwargs()
        self.assertEqual(kwargs["collection_acron_list"], ["scl"])
        self.assertEqual(kwargs["journal_acron_list"], ["bjmbr", "rsp"])
        self.assertEqual(kwargs["publication_year"], "2020")
        self.assertEqual(kwargs["issue_folder"], "v10n2")
        self.assertEqual(sorted(kwargs["status"]), ["BLOCKED", "TODO"])
        self.assertIs(kwargs["force_update"], True)
        self.assertIs(kwargs["delete_article_which_is_duplicated"], True)
        self.assertIs(kwargs["delete_sps_pkg_which_is_duplicated"], False)
        self.assertIs(kwargs["generate_problem_report"], False)
        self.assertIsNone(kwargs["problem_report_max_items"])

    def test_invalid_values(self):
        form = get_task("publish_issues").build_form(
            data={"publication_year": "20", "collection_acron": "nope"}
        )
        self.assertFalse(form.is_valid())
        self.assertIn("publication_year", form.errors)
        self.assertIn("collection_acron", form.errors)

    def test_status_does_not_offer_ignored(self):
        form = get_task("migrate_and_publish_issues").build_form()
        values = [v for v, _label in form.fields["status"].choices]
        self.assertIn("TODO", values)
        self.assertNotIn("IGNORED", values)


class ParentTaskViewsTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="admin", email="a@example.com", password="x"
        )
        Collection.get_or_create(acron="scl", name="SciELO Brasil", user=self.admin)
        self.client.force_login(self.admin)
        self.index_url = reverse("task_launcher:index")

    def test_index_lists_parent_tasks_and_recent_runs(self):
        TaskTracker.create(name="proc.tasks.task_publish_journals", item="scl-rsp")
        response = self.client.get(self.index_url)
        self.assertEqual(response.status_code, 200)
        for parent_task in PARENT_TASKS:
            self.assertContains(
                response, reverse("task_launcher:run", args=[parent_task.key])
            )
        self.assertContains(response, "scl-rsp")
        self.assertContains(
            response,
            reverse("wagtailsnippets_tracker_tasktracker:list")
            + "?name=proc.tasks.task_publish_journals",
        )

    def test_menu_shows_run_tasks(self):
        response = self.client.get(reverse("wagtailadmin_home"))
        self.assertContains(response, self.index_url)

    def test_run_tasks_is_first_item_of_scheduled_tasks_menu(self):
        from django.test import RequestFactory
        from wagtail.admin.menu import admin_menu

        request = RequestFactory().get("/admin/")
        request.user = self.admin
        top_level = admin_menu.render_component(request)
        scheduled = next(i for i in top_level if i.name == "scheduled-tasks")
        self.assertEqual(scheduled.menu_items[0].url, self.index_url)
        self.assertNotIn("run-tasks", [i.name for i in top_level])
        # o menu compartilhado não é alterado
        again = next(
            i for i in admin_menu.render_component(request) if i.name == "scheduled-tasks"
        )
        urls = [i.url for i in again.menu_items]
        self.assertEqual(urls.count(self.index_url), 1)

    def test_each_form_renders(self):
        for parent_task in PARENT_TASKS:
            with self.subTest(task=parent_task.key):
                response = self.client.get(
                    reverse("task_launcher:run", args=[parent_task.key])
                )
                self.assertEqual(response.status_code, 200)
                for name in parent_task.field_names:
                    self.assertContains(response, f'name="{name}"')

    def test_unknown_task_is_404(self):
        # o LocaleMiddleware redireciona o 404 para a URL com o idioma
        response = self.client.get(
            reverse("task_launcher:run", args=["nope"]), follow=True
        )
        self.assertEqual(response.status_code, 404)

    def test_post_schedules_the_task(self):
        url = reverse("task_launcher:run", args=["publish_issues"])
        with patch("proc.tasks.task_publish_issues.delay") as delay:
            response = self.client.post(
                url,
                {"collection_acron": "scl", "journal_acron": "rsp", "verify": "on"},
            )
        self.assertRedirects(response, self.index_url, fetch_redirect_response=False)
        delay.assert_called_once_with(
            user_id=self.admin.id,
            username="admin",
            collection_acron="scl",
            journal_acron="rsp",
            publication_year=None,
            issue_folder=None,
            force_update=False,
            verify=True,
        )

    def test_invalid_post_does_not_schedule(self):
        url = reverse("task_launcher:run", args=["publish_issues"])
        with patch("proc.tasks.task_publish_issues.delay") as delay:
            response = self.client.post(url, {"publication_year": "abc"})
        self.assertEqual(response.status_code, 200)
        delay.assert_not_called()

    def test_only_superusers(self):
        staff = User.objects.create_user(username="editor", password="x")
        staff.user_permissions.add(Permission.objects.get(codename="access_admin"))
        self.client.force_login(staff)
        urls = [
            self.index_url,
            reverse("task_launcher:run", args=["publish_issues"]),
        ]
        for url in urls:
            # o admin do Wagtail transforma o PermissionDenied em redirecionamento
            response = self.client.get(url)
            self.assertIn(response.status_code, (302, 403), url)
            if response.status_code == 302:
                self.assertNotIn("/tracker/tasks/", response["Location"], url)
        with patch("proc.tasks.task_publish_issues.delay") as delay:
            self.client.post(urls[1], {})
        delay.assert_not_called()
        home = self.client.get(reverse("wagtailadmin_home"))
        self.assertNotContains(home, self.index_url)
