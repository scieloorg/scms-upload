import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import (
    ImproperlyConfigured,
    PermissionDenied,
    ValidationError,
)
from django.http import Http404
from django.test import TestCase
from django.urls import reverse
from wagtail.admin.widgets import Button
from wagtail.snippets.views.snippets import SnippetViewSet

from article.models import Article
from collection.models import Collection
from core.users.permission_policies import TeamScopedSnippetViewSetMixin
from issue.models import Issue
from journal.models import JournalCollection
from team.models import (
    CollectionMembership,
    Company,
    CompanyMembership,
    JournalCompanyContract,
    JournalMembership,
)
from upload.admin_buttons import get_package_action_buttons
from upload.authorization import user_can_act_on_package
from upload.bulk_actions.republish import RepublishPublicBulkAction
from upload.filters import DocumentFilterSet
from upload.models import (
    Package,
    PackageZip,
    PkgValidationResult,
    ReadyToPublishPackage,
    UploadProcResult,
    ValidationReport,
    choices,
)
from upload.permissions import PUBLISH_PACKAGE, REQUEST_CORRECTION
from upload.publication_results import PUBLICATION_ATTEMPT_PREFIX
from upload.querysets import get_scoped_package_queryset, packages_for_submissions
from upload.tasks import task_republish_articles
from upload.tests.factories import populate_package_scope
from upload.wagtail_hooks import (
    PackageViewSet,
    PackageZipViewSet,
    QualityAnalysisPackageViewSet,
    ReadyToPublishPackageViewSet,
    ValidationReportViewSet,
    ValidationViewSet,
)

User = get_user_model()


class PackageScopingTest(TestCase):
    def setUp(self):
        populate_package_scope(self)

    def test_analyst_sees_packages_in_collection(self):
        request = self.factory.get("/admin/upload/documents/")
        request.user = self.analyst_user

        viewset = PackageViewSet()
        qs = viewset.get_queryset(request)

        self.assertIn(self.package_1, qs)
        self.assertNotIn(self.package_2, qs)

    def test_package_queryset_filters_by_package_zip_id(self):
        request = self.factory.get(
            "/admin/upload/documents/",
            {"pkg_zip_id": self.pkg_zip_1.pk},
        )
        request.user = self.superuser

        qs = PackageViewSet().get_queryset(request)

        self.assertIn(self.package_1, qs)
        self.assertNotIn(self.package_2, qs)

    def test_company_user_sees_only_own_contracted_packages(self):
        request = self.factory.get("/admin/upload/documents/")
        request.user = self.company_user

        viewset = PackageViewSet()
        qs = viewset.get_queryset(request)

        self.assertIn(self.package_1, qs)
        self.assertNotIn(self.package_2, qs)

    def test_user_without_contract_sees_no_packages(self):
        request = self.factory.get("/admin/upload/documents/")
        request.user = self.unrelated_user

        viewset = PackageViewSet()
        qs = viewset.get_queryset(request)

        self.assertEqual(qs.count(), 0)

    def test_validation_reports_and_results_follow_package_scope(self):
        scoped_report = ValidationReport.objects.create(
            package=self.package_1,
            category=choices.VAL_CAT_XML_FORMAT,
            creator=self.superuser,
        )
        unrelated_report = ValidationReport.objects.create(
            package=self.package_2,
            category=choices.VAL_CAT_XML_FORMAT,
            creator=self.superuser,
        )
        scoped_result = PkgValidationResult(
            report=scoped_report,
            creator=self.superuser,
        )
        scoped_result.save()
        unrelated_result = PkgValidationResult(
            report=unrelated_report,
            creator=self.superuser,
        )
        unrelated_result.save()
        request = self.factory.get("/admin/snippets/upload/validationreport/")
        request.user = self.analyst_user

        report_queryset = ValidationReportViewSet().get_queryset(request)
        result_queryset = ValidationViewSet().get_queryset(request)

        self.assertIn(scoped_report, report_queryset)
        self.assertNotIn(unrelated_report, report_queryset)
        self.assertIn(scoped_result, result_queryset)
        self.assertNotIn(unrelated_result, result_queryset)

    def test_company_user_package_zip_scoping(self):
        request = self.factory.get("/admin/upload/submissions/")
        request.user = self.company_user

        viewset = PackageZipViewSet()
        qs = viewset.get_queryset(request)

        self.assertEqual(qs.count(), 1)
        self.assertIn(self.pkg_zip_1, qs)

    def test_collection_member_sees_package_zip_from_scoped_package(self):
        request = self.factory.get("/admin/upload/submissions/")
        request.user = self.analyst_user

        qs = PackageZipViewSet().get_queryset(request)

        self.assertIn(self.pkg_zip_1, qs)

    def test_package_deletion_is_denied_by_native_policy(self):
        viewset = PackageViewSet()

        self.assertFalse(
            viewset.permission_policy.user_has_permission(
                self.superuser,
                "delete",
            )
        )

        request = self.factory.get(
            f"/admin/upload/documents/delete/{self.package_1.pk}/"
        )
        request.user = self.superuser

        with self.assertRaises(PermissionDenied):
            viewset.delete_view(request, pk=str(self.package_1.pk))

    def test_package_inspect_renders_actions_for_each_responsibility(self):
        inspect_url = reverse(
            "wagtailsnippets_upload_package:inspect", args=[self.package_1.pk]
        )
        decisions_url = reverse(
            "wagtailsnippets_upload_readytopublishpackage:edit",
            args=[self.package_1.pk],
        )
        finish_url = (
            reverse("upload:finish_deposit") + f"?package_id={self.package_1.pk}"
        )

        for user in (self.superuser, self.company_user):
            self.client.force_login(user)
            self.assertContains(self.client.get(inspect_url), finish_url)

        self.client.force_login(self.analyst_user)
        response = self.client.get(inspect_url)
        self.assertContains(response, decisions_url)
        self.assertNotContains(response, finish_url)

    def test_delegated_reviewer_cannot_submit_responses(self):
        self.package_1.assignee = self.analyst_user
        self.package_1.save(update_fields=["assignee"])
        self.client.force_login(self.analyst_user)

        response = self.client.post(
            reverse("upload:finish_deposit"), {"package_id": self.package_1.pk}
        )

        self.assertRedirects(
            response, reverse("wagtailadmin_home"), fetch_redirect_response=False
        )

    def test_decision_navigation_returns_to_documents(self):
        self.client.force_login(self.superuser)
        for model in ("qapackage", "readytopublishpackage"):
            with self.subTest(model=model):
                response = self.client.get(
                    reverse(
                        f"wagtailsnippets_upload_{model}:edit",
                        args=[self.package_1.pk],
                    )
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.context["view"].index_url_name,
                    "wagtailsnippets_upload_package:list",
                )

    def test_archive_navigation_opens_archived_document_queue(self):
        self.client.force_login(self.superuser)
        self.package_1.status = choices.PACKAGE_STATUS_ARCHIVED
        self.package_1.save()
        response = self.client.get(
            reverse("wagtailsnippets_upload_package:list"), {"queue": "archived"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.package_1, response.context["object_list"])
        selected = [q for q in response.context["document_queues"] if q["selected"]]

        self.assertEqual(len(selected), 1)
        self.assertIn("queue=archived", selected[0]["url"])

    def test_inactive_membership_denies_native_upload_policy(self):
        CollectionMembership.objects.filter(user=self.analyst_user).update(
            is_active=False
        )

        self.assertFalse(
            PackageViewSet().permission_policy.user_has_permission(
                self.analyst_user,
                "view",
            )
        )

    @patch("upload.models.Package.finish_deposit", return_value=True)
    def test_finish_deposit_requires_post_confirmation(self, finish_deposit):
        self.client.force_login(self.superuser)
        url = reverse("upload:finish_deposit")

        response = self.client.get(url, {"package_id": self.package_1.pk})

        self.assertEqual(response.status_code, 200)
        finish_deposit.assert_not_called()

        response = self.client.post(url, {"package_id": self.package_1.pk})

        self.assertEqual(response.status_code, 302)
        finish_deposit.assert_called_once()

    def test_archive_package_requires_post_confirmation(self):
        self.package_1.status = choices.PACKAGE_STATUS_UNEXPECTED
        self.package_1.save(update_fields=["status"])
        self.client.force_login(self.superuser)
        url = reverse("upload:archive_package")

        response = self.client.get(url, {"package_id": self.package_1.pk})
        self.package_1.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.package_1.status, choices.PACKAGE_STATUS_UNEXPECTED)

        response = self.client.post(url, {"package_id": self.package_1.pk})
        self.package_1.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.package_1.status, choices.PACKAGE_STATUS_ARCHIVED)

    def test_archive_respects_change_scope_and_allows_own_unidentified_package(self):
        self.add_company_scope_outside_collection()
        user = self.analyst_user
        user.groups.add(Group.objects.get(name="Gestores de coleção"))
        own = Package.objects.create(
            creator=user, status=choices.PACKAGE_STATUS_UNEXPECTED
        )
        url = reverse("upload:archive_package")
        self.client.force_login(user)

        for package, allowed in (
            (self.package_1, True),
            (self.package_2, False),
            (own, True),
        ):
            with self.subTest(package=package.pk):
                package.status = choices.PACKAGE_STATUS_UNEXPECTED
                package.save(update_fields=["status"])
                self.assertIn(package, get_scoped_package_queryset(user))
                data = {"package_id": package.pk}
                button_urls = {
                    button.url
                    for button in get_package_action_buttons(user, package, Button)
                }
                self.assertEqual(
                    f"{url}?package_id={package.pk}" in button_urls, allowed
                )

                self.assertEqual(
                    self.client.get(url, data, follow=not allowed).status_code,
                    200 if allowed else 404,
                )
                package.refresh_from_db()
                self.assertEqual(package.status, choices.PACKAGE_STATUS_UNEXPECTED)
                self.assertEqual(
                    self.client.post(url, data, follow=not allowed).status_code,
                    302 if allowed else 404,
                )
                package.refresh_from_db()
                self.assertEqual(
                    package.status,
                    choices.PACKAGE_STATUS_ARCHIVED
                    if allowed
                    else choices.PACKAGE_STATUS_UNEXPECTED,
                )

    @patch("upload.tasks.task_publish_issue_articles.delay")
    @patch("upload.tasks.task_upload_workflow_publish_article.delay")
    def test_republication_worker_preserves_manual_selection_and_scheduled_issues(
        self, publish, publish_issue
    ):
        user = self.analyst_user
        issue = Issue.objects.create(journal=self.journal_1, creator=user)
        selected = self.package_1
        selected.issue = issue
        selected.article = Article.objects.create(
            journal=issue.journal, issue=issue, creator=user
        )
        selected.status = choices.PACKAGE_STATUS_PREVIEW
        selected.save()
        Package.objects.create(
            journal=issue.journal,
            issue=issue,
            article=Article.objects.create(
                journal=issue.journal, issue=issue, creator=user
            ),
            creator=user,
            status=choices.PACKAGE_STATUS_PREVIEW,
        )

        for package_ids in ([], [selected.pk, self.package_2.pk]):
            task_republish_articles.run(user_id=user.pk, package_ids=package_ids)
        publish.assert_not_called()
        publish_issue.assert_not_called()

        task_republish_articles.run(
            user_id=user.pk, package_ids=[selected.pk], website_kind="QA"
        )
        publish.assert_called_once_with(
            user.pk,
            user.username,
            ["QA"],
            upload_package_id=selected.pk,
            collection_websites=selected.get_collection_websites(["QA"]),
        )
        publish_issue.assert_not_called()
        publish.reset_mock()

        CollectionMembership.objects.filter(user=user).update(is_active=False)
        task_republish_articles.run(user_id=user.pk, package_ids=[selected.pk])
        publish.assert_not_called()
        publish_issue.assert_not_called()

        task_republish_articles.run(username=self.superuser.username)
        publish.assert_not_called()
        publish_issue.assert_called_once_with(
            issue_id=issue.pk,
            username=self.superuser.username,
            user_id=None,
            timeout=None,
            website_kind=None,
        )

    @patch("upload.views.publication.task_republish_articles.delay")
    def test_republish_rejects_entire_selection_with_out_of_scope_package(self, delay):
        self.client.force_login(self.analyst_user)

        response = self.client.post(
            reverse("upload:republish_selected"),
            {
                "package_ids": f"{self.package_1.pk},{self.package_2.pk}",
                "website_kind": "QA",
            },
        )

        self.assertEqual(response.status_code, 302)
        delay.assert_not_called()

    def test_republish_requires_post_confirmation(self):
        self.client.force_login(self.analyst_user)

        response = self.client.get(
            reverse("upload:republish_selected"),
            {"package_ids": str(self.package_1.pk)},
        )

        self.assertEqual(response.status_code, 200)

    @patch("upload.views.publication.task_republish_articles.delay")
    def test_republish_schedules_only_authorized_selection(self, delay):
        self.analyst_user.refresh_from_db()

        self.assertTrue(self.analyst_user.has_perm("upload.republish_package"))
        self.assertIn(
            self.package_1,
            get_scoped_package_queryset(self.analyst_user),
        )
        self.client.force_login(self.analyst_user)

        response = self.client.post(
            reverse("upload:republish_selected"),
            {
                "package_ids": str(self.package_1.pk),
                "website_kind": "QA",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            reverse("wagtailsnippets_upload_package:list"),
        )
        delay.assert_called_once_with(
            username=self.analyst_user.username,
            user_id=self.analyst_user.id,
            website_kind="QA",
            package_ids=[self.package_1.pk],
        )

    def test_unconfigured_viewset_raises_improperly_configured(self):
        class BadViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
            model = Package

        viewset = BadViewSet()
        request = self.factory.get("/admin/upload/documents/")
        request.user = self.superuser

        with self.assertRaises(ImproperlyConfigured):
            viewset.get_queryset(request)

    def test_multiple_scoping_strategies_raises_improperly_configured(self):
        class ConflictedViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
            model = Package
            journal_field = "journal"
            allow_unscoped_queryset = True

        viewset = ConflictedViewSet()
        request = self.factory.get("/admin/upload/documents/")
        request.user = self.superuser

        with self.assertRaises(ImproperlyConfigured):
            viewset.get_queryset(request)

    def test_allow_unscoped_queryset_succeeds(self):
        class GlobalViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
            model = Package
            allow_unscoped_queryset = True

        viewset = GlobalViewSet()
        request = self.factory.get("/admin/upload/documents/")
        request.user = self.superuser

        qs = viewset.get_queryset(request)

        self.assertGreaterEqual(qs.count(), 2)

    def test_object_level_enforcement_raises_404_for_out_of_scope_object(self):
        package_ct = ContentType.objects.get_for_model(Package)
        for perm in Permission.objects.filter(content_type=package_ct):
            self.company_user.user_permissions.add(perm)

        class ScopedPackageViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
            model = Package
            journal_field = "journal"

        viewset = ScopedPackageViewSet()

        # Edit View
        request = self.factory.get(f"/admin/upload/documents/edit/{self.package_2.pk}/")
        request.user = self.company_user

        with self.assertRaises(Http404):
            viewset.edit_view(request, pk=str(self.package_2.pk))

        # Delete View
        request = self.factory.get(
            f"/admin/upload/documents/delete/{self.package_2.pk}/"
        )
        request.user = self.company_user

        with self.assertRaises(Http404):
            viewset.delete_view(request, pk=str(self.package_2.pk))

        # Inspect View
        request = self.factory.get(
            f"/admin/upload/documents/inspect/{self.package_2.pk}/"
        )
        request.user = self.company_user

        with self.assertRaises(Http404):
            viewset.inspect_view(request, pk=str(self.package_2.pk))

        # Copy View
        request = self.factory.get(f"/admin/upload/documents/copy/{self.package_2.pk}/")
        request.user = self.company_user

        with self.assertRaises(Http404):
            viewset.copy_view(request, pk=str(self.package_2.pk))

    def test_object_level_enforcement_allows_in_scope_object(self):
        package_ct = ContentType.objects.get_for_model(Package)
        for perm in Permission.objects.filter(content_type=package_ct):
            self.company_user.user_permissions.add(perm)

        class ScopedPackageViewSet(TeamScopedSnippetViewSetMixin, SnippetViewSet):
            model = Package
            journal_field = "journal"

        viewset = ScopedPackageViewSet()

        # In-scope inspect view execution succeeds
        request = self.factory.get(
            f"/admin/upload/documents/inspect/{self.package_1.pk}/"
        )
        request.user = self.company_user
        response = viewset.inspect_view(request, pk=str(self.package_1.pk))

        self.assertEqual(response.status_code, 200)

    def test_actual_upload_custom_views_reject_out_of_scope_object(self):
        inspect_request = self.factory.get(
            f"/admin/upload/documents/inspect/{self.package_2.pk}/"
        )
        inspect_request.user = self.company_user

        with self.assertRaises(Http404):
            PackageViewSet().inspect_view(
                inspect_request,
                pk=str(self.package_2.pk),
            )

        edit_request = self.factory.get(
            f"/admin/upload/quality-review/edit/{self.package_2.pk}/"
        )
        edit_request.user = self.company_user

        with self.assertRaises(Http404):
            QualityAnalysisPackageViewSet().edit_view(
                edit_request,
                pk=str(self.package_2.pk),
            )

    def correction_form(
        self, user, responsible, decision=choices.PACKAGE_STATUS_PENDING_CORRECTION
    ):
        return ReadyToPublishPackageViewSet().get_form_class()(
            data={
                "qa_decision": decision,
                "qa_comment": "Corrigir a identificação da revista.",
                "correction_assignee": responsible.pk,
                "analyst": json.dumps({"pk": self.package_1.analyst_id}),
                "article": "null",
                "linked": "[]",
                "order": 0,
                "upload_proc_result-TOTAL_FORMS": "0",
                "upload_proc_result-INITIAL_FORMS": "0",
                "upload_proc_result-MIN_NUM_FORMS": "0",
                "upload_proc_result-MAX_NUM_FORMS": "1000",
            },
            instance=self.package_1,
            for_user=user,
        )

    def add_company_scope_outside_collection(self):
        self.analyst_user.is_staff = True
        self.analyst_user.save()
        company = Company.objects.create(name="Beta XML", creator=self.superuser)
        colleague = User.objects.create_user(username="beta_depositor")
        for user in (self.analyst_user, colleague):
            user.groups.add(Group.objects.get(name="Membros de empresa"))
            CompanyMembership.objects.create(
                user=user,
                company=company,
            )
        JournalCompanyContract.objects.create(
            company=company,
            journal=self.journal_2,
            is_active=True,
            creator=self.superuser,
        )
        self.package_2.creator = colleague
        self.package_2.status = choices.PACKAGE_STATUS_PREVIEW
        self.package_2.save()

        return colleague

    def test_combined_profiles_share_documents_but_not_other_company_submissions(self):
        self.add_company_scope_outside_collection()
        other_company_package = Package.objects.create(
            journal=self.journal_2,
            creator=self.unrelated_user,
            status=choices.PACKAGE_STATUS_PREVIEW,
        )

        scoped = get_scoped_package_queryset(self.analyst_user)

        self.assertIn(self.package_1, scoped)
        self.assertIn(self.package_2, scoped)
        self.assertIn(other_company_package, scoped)
        self.assertNotIn(
            other_company_package, packages_for_submissions(self.analyst_user)
        )

    def test_mixed_roles_only_allow_decisions_in_the_analyst_scope(self):
        colleague = self.add_company_scope_outside_collection()
        outside = Collection.objects.create(acron="psi", creator=self.superuser)
        JournalCollection.objects.create(
            collection=outside, journal=self.journal_2, creator=self.superuser
        )
        self.client.force_login(self.analyst_user)

        for package, allowed in ((self.package_1, True), (self.package_2, False)):
            with self.subTest(package=package.pk):
                decision_url = reverse(
                    "wagtailsnippets_upload_readytopublishpackage:edit",
                    args=[package.pk],
                )
                document = self.client.get(
                    reverse("wagtailsnippets_upload_package:inspect", args=[package.pk])
                )
                self.assertEqual(document.status_code, 200)
                if allowed:
                    self.assertContains(document, decision_url)
                    self.assertEqual(self.client.get(decision_url).status_code, 200)
                else:
                    self.assertNotContains(document, decision_url)
                    self.assertRedirects(
                        self.client.get(decision_url),
                        reverse("wagtailadmin_home"),
                        fetch_redirect_response=False,
                    )
                    data = self.correction_form(self.analyst_user, colleague).data
                    self.assertRedirects(
                        self.client.post(decision_url, data),
                        reverse("wagtailadmin_home"),
                        fetch_redirect_response=False,
                    )
                    package.refresh_from_db()
                    self.assertIsNone(package.qa_decision)

    def test_publication_rejects_linked_packages_and_articles_from_company_only_scope(
        self,
    ):
        self.add_company_scope_outside_collection()
        article = Article.objects.create(journal=self.journal_2, creator=self.superuser)
        for field, value in (
            ("article", json.dumps({"pk": article.pk})),
            ("linked", json.dumps([{"pk": self.package_2.pk}])),
        ):
            with self.subTest(field=field):
                form = self.correction_form(
                    self.analyst_user,
                    self.analyst_user,
                    choices.PACKAGE_STATUS_READY_TO_PUBLISH,
                )
                form.data[field] = value

                self.assertFalse(form.is_valid())
                if field == "article":
                    self.assertNotIn("article", form.fields)
                    self.assertTrue(form.non_field_errors())
                else:
                    self.assertIn(field, form.errors)

    def test_publication_permission_does_not_follow_a_journal_membership(self):
        self.analyst_user.groups.add(Group.objects.get(name="Membros de periódico"))
        JournalMembership.objects.create(
            user=self.analyst_user,
            journal=self.journal_2,
        )

        self.assertIn(self.package_2, get_scoped_package_queryset(self.analyst_user))
        self.assertTrue(self.analyst_user.has_perm("upload.publish_package"))
        self.assertFalse(
            user_can_act_on_package(self.analyst_user, PUBLISH_PACKAGE, self.package_2)
        )
        self.assertTrue(
            user_can_act_on_package(
                self.analyst_user, REQUEST_CORRECTION, self.package_2
            )
        )

    @patch("upload.views.publication.task_upload_workflow_publish_article.apply_async")
    @patch("upload.views.publication.task_republish_articles.delay")
    def test_mixed_roles_reject_publication_retry_and_entire_republish_selection(
        self, republish, retry
    ):
        self.add_company_scope_outside_collection()
        self.package_2.status = choices.PACKAGE_STATUS_READY_TO_PUBLISH
        self.package_2.save()
        attempt = UploadProcResult.create(
            self.analyst_user,
            self.package_2,
            f"{PUBLICATION_ATTEMPT_PREFIX} ['PUBLIC']",
        )
        attempt.finish(
            self.analyst_user,
            completed=False,
            detail={"state": "failed", "websites": ["PUBLIC"]},
        )
        self.client.force_login(self.analyst_user)

        for method in (self.client.get, self.client.post):
            response = method(
                reverse("upload:retry_publication"),
                {"package_id": self.package_2.pk},
                follow=True,
            )
            self.assertEqual(response.status_code, 404)
            response = method(
                reverse("upload:republish_selected"),
                {
                    "package_ids": f"{self.package_1.pk},{self.package_2.pk}",
                    "website_kind": "PUBLIC",
                },
            )
            self.assertEqual(response.status_code, 302)

        retry.assert_not_called()
        republish.assert_not_called()

        request = self.factory.post("/")
        request.user = self.analyst_user

        with patch(
            "upload.bulk_actions.republish.task_republish_articles.delay"
        ) as native_republish:
            bulk_request = self.factory.get(
                "/", {"id": [self.package_1.pk, self.package_2.pk]}
            )
            bulk_request.user = self.analyst_user
            with self.assertRaises(PermissionDenied):
                RepublishPublicBulkAction(
                    bulk_request, ReadyToPublishPackage
                ).get_actionable_objects()
            with self.assertRaises(PermissionDenied):
                RepublishPublicBulkAction.execute_action(
                    [], website_kind="PUBLIC", request=request
                )
            with self.assertRaises(PermissionDenied):
                RepublishPublicBulkAction.execute_action(
                    [self.package_1, self.package_2],
                    website_kind="PUBLIC",
                    request=request,
                )
            native_republish.assert_not_called()
            self.assertEqual(
                RepublishPublicBulkAction.execute_action(
                    [self.package_1],
                    website_kind="PUBLIC",
                    request=request,
                ),
                (1, 0),
            )
            native_republish.assert_called_once()

    def test_direct_permission_does_not_replace_a_role_authorized_for_the_journal(self):
        self.company_user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="upload",
                codename=PUBLISH_PACKAGE,
            )
        )
        user = User.objects.get(pk=self.company_user.pk)
        self.assertTrue(user.has_perm("upload.publish_package"))
        self.assertFalse(user_can_act_on_package(user, PUBLISH_PACKAGE, self.package_1))

    def test_correction_is_assigned_to_company_colleague_and_stays_active(self):
        colleague = User.objects.create_user(username="colleague")
        colleague.groups.add(Group.objects.get(name="Membros de empresa"))
        CompanyMembership.objects.create(
            user=colleague,
            company=self.company,
            is_active=True,
        )
        self.package_1.analyst = CollectionMembership.objects.get(
            user=self.analyst_user
        )
        self.package_1.save()
        form = self.correction_form(self.analyst_user, colleague)
        form.data["order"] = "999"
        form.data["force_journal_publication"] = "on"

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["order"], self.package_1.order)
        self.assertFalse(form.cleaned_data["force_journal_publication"])
        package = form.save_all(self.analyst_user)

        self.assertTrue(package.process_qa_decision(self.analyst_user))
        package.refresh_from_db()

        self.assertEqual(package.assignee, colleague)
        self.assertEqual(package.analyst.user, self.analyst_user)
        self.assertEqual(package.status, choices.PACKAGE_STATUS_PENDING_CORRECTION)
        request = self.factory.get("/")
        request.user = colleague

        self.assertIn(package, PackageViewSet().get_queryset(request))
        request.user = self.analyst_user

        self.assertNotIn(package, QualityAnalysisPackageViewSet().get_queryset(request))

    def test_company_member_can_review_but_cannot_decide(self):
        self.client.force_login(self.company_user)
        package = self.package_1
        document = self.client.get(
            reverse("wagtailsnippets_upload_package:inspect", args=[package.pk])
        )
        self.assertEqual(document.status_code, 200)
        self.assertContains(
            document, reverse("upload:finish_deposit") + f"?package_id={package.pk}"
        )

        data = self.correction_form(self.company_user, self.company_user).data
        for model in ("readytopublishpackage", "qapackage"):
            with self.subTest(model=model):
                url = reverse(f"wagtailsnippets_upload_{model}:edit", args=[package.pk])
                self.assertNotContains(document, url)
                self.assertRedirects(
                    self.client.get(url),
                    reverse("wagtailadmin_home"),
                    fetch_redirect_response=False,
                )
                self.assertRedirects(
                    self.client.post(url, data),
                    reverse("wagtailadmin_home"),
                    fetch_redirect_response=False,
                )

        package.refresh_from_db()
        self.assertEqual(package.status, choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS)
        self.assertIsNone(package.qa_decision)

    def test_exceptional_publication_requires_a_reason_in_the_form(self):
        self.package_1.critical_errors = 1
        form = self.correction_form(
            self.superuser, self.superuser, choices.PACKAGE_STATUS_READY_TO_PUBLISH
        )

        self.assertFalse(form.is_valid())
        self.assertIn("critical_approval_reason", form.errors)

    def test_correction_rejects_recipient_outside_company_and_missing_reason(self):
        form = self.correction_form(self.analyst_user, self.unrelated_user)
        form.data["qa_comment"] = " "

        self.assertFalse(form.is_valid())
        self.assertIn("correction_assignee", form.errors)
        self.assertIn("qa_comment", form.errors)

    def test_companies_share_documents_but_not_correction_assignees(self):
        other_company = Company.objects.create(name="Other", creator=self.superuser)
        self.unrelated_user.groups.add(Group.objects.get(name="Membros de empresa"))
        CompanyMembership.objects.create(
            company=other_company,
            user=self.unrelated_user,
            is_active=True,
        )
        JournalCompanyContract.objects.create(
            company=other_company,
            journal=self.journal_1,
            is_active=True,
            creator=self.superuser,
        )
        self.package_2.journal = self.journal_1
        self.package_2.save()

        self.assertIn(self.package_2, get_scoped_package_queryset(self.company_user))
        self.assertNotIn(self.package_2, packages_for_submissions(self.company_user))
        form = self.correction_form(self.company_user, self.unrelated_user)

        self.assertFalse(form.is_valid())
        self.assertIn("correction_assignee", form.errors)

    def test_pending_correction_can_be_reassigned_with_decision_history(self):
        form = self.correction_form(self.analyst_user, self.company_user)

        self.assertTrue(form.is_valid(), form.errors)
        package = form.save_all(self.analyst_user)
        package.process_qa_decision(self.analyst_user)
        original = package.upload_proc_result.get(name="process_qa_decision")
        self.package_1.refresh_from_db()
        form = self.correction_form(self.analyst_user, self.company_user)
        form.data["qa_comment"] = "Conferir também as referências."

        self.assertTrue(form.is_valid(), form.errors)
        package = form.save_all(self.analyst_user)
        package.process_qa_decision(self.analyst_user)
        original.refresh_from_db()

        self.assertEqual(
            original.detail["comment"], "Corrigir a identificação da revista."
        )
        self.assertEqual(
            package.upload_proc_result.filter(name="process_qa_decision").count(), 2
        )
        self.client.force_login(self.analyst_user)
        response = self.client.get(f"/admin/upload/decisions/edit/{package.pk}/")

        self.assertEqual(response.status_code, 200)

    def test_document_queues_count_only_visible_documents(self):
        self.package_1.status = choices.PACKAGE_STATUS_PENDING_CORRECTION
        self.package_1.assignee = self.company_user
        self.package_1.save()
        self.client.force_login(self.company_user)
        response = self.client.get("/admin/upload/documents/?queue=mine")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["object_list"]), [self.package_1])
        counts = {
            str(item["label"]): item["count"]
            for item in response.context["document_queues"]
        }

        self.assertEqual(max(counts.values()), 1)

        filtered = self.client.get(
            "/admin/upload/documents/results/",
            {"queue": "mine", "status": choices.DOCUMENT_WORK_STATUS_NO_PENDING_WORK},
        )

        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(list(filtered.context["object_list"]), [])
        self.assertContains(filtered, 'class="document-queues"')
        self.assertEqual(
            {item["count"] for item in filtered.context["document_queues"]}, {0}
        )
        self.package_1.status = choices.PACKAGE_STATUS_ARCHIVED
        self.package_1.save()
        response = self.client.get("/admin/upload/documents/")

        self.assertEqual(list(response.context["object_list"]), [])
        response = self.client.get("/admin/upload/documents/?queue=archived")

        self.assertEqual(list(response.context["object_list"]), [self.package_1])

    def test_review_can_be_delegated_to_journal_member_without_publication_right(self):
        reviewer = User.objects.create_user(username="journal_reviewer", is_staff=True)
        reviewer.groups.add(Group.objects.get(name="Membros de periódico"))
        JournalMembership.objects.create(
            user=reviewer,
            journal=self.journal_1,
            is_active=True,
        )

        self.package_1.status = choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS
        self.package_1.save(update_fields=["status"])

        saved = Package.delegate_review(
            self.company_user, self.package_1.pk, reviewer.pk, ""
        )
        saved.refresh_from_db()

        self.assertEqual(saved.assignee, reviewer)
        self.assertEqual(saved.status, choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS)
        self.assertFalse(reviewer.has_perm("upload.publish_package"))
        self.assertIn(saved, get_scoped_package_queryset(reviewer))

        with self.assertRaises(ValidationError):
            Package.delegate_review(
                self.company_user, self.package_1.pk, self.unrelated_user.pk, ""
            )

    def test_document_status_filter_matches_display_and_includes_archived(self):
        self.client.force_login(self.company_user)
        self.package_1.status = choices.PACKAGE_STATUS_PREVIEW
        self.package_1.qa_ws_status = choices.PUBLISHED
        self.package_1.public_ws_status = choices.UNRELEASED
        self.package_1.save()
        url = reverse("wagtailsnippets_upload_package:list")

        status = choices.DOCUMENT_WORK_STATUS_AWAITING_PUBLICATION_DECISION
        response = self.client.get(url, {"status": status})

        self.assertEqual(list(response.context["object_list"]), [self.package_1])
        status_field = DocumentFilterSet().form.fields["status"]

        self.assertEqual(
            str(dict(status_field.choices)[status]),
            str(self.package_1.work_status_label()),
        )
        self.assertEqual(
            str(status_field.label),
            str(Package.work_status_label.short_description),
        )
        response = self.client.get(
            url,
            {
                "qa_ws_status": choices.PUBLISHED,
                "public_ws_status": choices.UNRELEASED,
            },
        )

        self.assertEqual(list(response.context["object_list"]), [self.package_1])
        response = self.client.get(url, {"public_ws_status": choices.PUBLISHED})

        self.assertEqual(list(response.context["object_list"]), [])

        self.package_1.status = choices.PACKAGE_STATUS_ARCHIVED
        self.package_1.save()
        response = self.client.get(
            url, {"status": choices.DOCUMENT_WORK_STATUS_ARCHIVED}
        )

        self.assertEqual(list(response.context["object_list"]), [self.package_1])
        self.assertNotIn(self.package_2, response.context["object_list"])
        response = self.client.get(url)

        self.assertEqual(list(response.context["object_list"]), [])

    def test_document_error_filters_select_presence_instead_of_exact_count(self):
        self.client.force_login(self.company_user)
        self.package_1.blocking_errors = 2
        self.package_1.critical_errors = 3
        self.package_1.save()
        url = reverse("wagtailsnippets_upload_package:list")

        for field in ("blocking_errors", "critical_errors"):
            with self.subTest(field=field):
                response = self.client.get(url, {field: "true"})
                self.assertEqual(
                    list(response.context["object_list"]), [self.package_1]
                )
                response = self.client.get(url, {field: "false"})
                self.assertEqual(list(response.context["object_list"]), [])

    def test_package_name_filter_is_partial_and_respects_scope(self):
        self.client.force_login(self.company_user)
        response = self.client.get("/admin/upload/documents/", {"package": "pkg"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["object_list"]), [self.package_1])
        response = self.client.get("/admin/upload/documents/", {"package": "missing"})

        self.assertEqual(list(response.context["object_list"]), [])

    def test_submission_filters_use_dates_and_document_presence_within_scope(self):
        self.client.force_login(self.company_user)
        empty = PackageZip.objects.create(name="empty", creator=self.company_user)
        url = "/admin/upload/submissions/"
        response = self.client.get(url, {"has_documents": "true"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["object_list"]), [self.pkg_zip_1])
        response = self.client.get(url, {"has_documents": "false"})

        self.assertEqual(list(response.context["object_list"]), [empty])
        response = self.client.get(url, {"created_from": "2099-01-01"})

        self.assertEqual(list(response.context["object_list"]), [])
