import pytest
from django.template import Context, Template
from django.urls import reverse
from django.utils.html import escape
from django.utils.translation import gettext

from article.models import Article, ArticleTitle
from upload import choices
from upload.models import (
    PkgValidationResult,
    ValidationReport,
    XMLError,
    XMLErrorReport,
    XMLInfo,
    XMLInfoReport,
)


def test_complete_long_text_is_saved_and_displayed(
    client, report_case, report_factory, result_factory
):
    report_model, result_model, route = report_case
    report = report_factory(report_model)
    message = "Full diagnostic <element> " * 45
    advice = "Correction guidance & context " * 45
    fields = {
        "message": message,
        "status": choices.VALIDATION_RESULT_SUCCESS,
        "data": {"apparent_line": 0, "data": {"ref_id": "ref-1"}},
    }
    if result_model is XMLError:
        fields.update(
            advice=advice, got_value="a  b", expected_value="a b", parent_id="aff1"
        )

    result = result_factory(report, result_model, **fields)
    result.refresh_from_db()

    assert result.message == message
    if result_model is XMLError:
        assert result.advice == advice

    response = client.get(reverse(f"upload:{route}", args=[report.pk]))
    html = response.content.decode()

    assert str(escape(message)) in html
    assert "<details" in html
    assert "ref-1" in html
    assert gettext("Approximate line: %(line)s") % {"line": 0} in html
    if result_model is XMLError:
        assert str(escape(advice)) in html
        assert "a  b" in html and "a b" in html and "aff1" in html
        assert 'name="reaction_' not in html


def test_packtools_result_shows_xml_element(
    client, report_case, report_factory, result_factory
):
    report_model, result_model, route = report_case
    report = report_factory(report_model)
    message = 'Line 87: <ref id="ref-1"> does not have <element-citation>'
    fields = {
        "message": message,
        "status": choices.VALIDATION_RESULT_SUCCESS,
        "data": {
            "title": "element-citation",
            "line": 87,
            "xpath": "/article/back/ref-list/ref[1]",
            "xml": '<ref id="ref-1">',
            "related": [],
            "message": message,
        },
    }
    result = result_factory(report, result_model, **fields)

    response = client.get(reverse(f"upload:{route}", args=[report.pk]))
    html = response.content.decode()

    assert str(escape(message)) in html
    element = escape('<ref id="ref-1">')
    assert f"<code>{element}</code>" in html
    assert gettext("Approximate line: %(line)s") % {"line": 87} not in html


@pytest.mark.parametrize(
    "status,creation,kind",
    [
        (choices.VALIDATION_RESULT_WARNING, choices.REPORT_CREATION_DONE, "warning"),
        (choices.VALIDATION_RESULT_BLOCKING, choices.REPORT_CREATION_DONE, "error"),
        (choices.VALIDATION_RESULT_SUCCESS, choices.REPORT_CREATION_DONE, "success"),
        (choices.VALIDATION_RESULT_FAILURE, choices.REPORT_CREATION_WIP, "processing"),
    ],
)
def test_document_summary_matches_report(
    report_scope, client, report_factory, result_factory, status, creation, kind
):
    report = report_factory(ValidationReport, creation=creation)
    result_factory(report, PkgValidationResult, status=status)
    response = client.get(
        reverse("wagtailsnippets_upload_package:inspect", args=[report_scope.package_1.pk]),
        {"tab": "validations"},
    )

    assert response.status_code == 200
    overview = client.get(
        reverse("wagtailsnippets_upload_package:inspect", args=[report_scope.package_1.pk])
    )
    assert overview.context["package_validation_state"] == kind
    assert response.context["reports"][0].validation_summary["state"] == kind
    assert report.validation_summary["state"] == kind
    if kind != "processing":
        assert not response.context["validation_in_progress"]

    labels = {
        "processing": gettext("Processing"),
        "error": gettext("Issues found"),
        "warning": gettext("Warnings found"),
        "success": gettext("No issues found"),
    }
    html = response.content.decode()
    if kind == "success":
        assert labels[kind] not in html
        assert html.count('class="validation-count validation-count-ok"') == 1
    elif kind == "processing":
        assert labels[kind] in html
    else:
        assert 'class="validation-count' in html

    assert 'name="reaction_' not in response.content.decode()


def test_document_summary_counts_saved_producer_responses(
    report_scope, client, report_factory, result_factory
):
    report = report_factory(XMLErrorReport)
    report.xml_producer_ack = None
    report.save(update_fields=["xml_producer_ack"])
    finding_to_fix = result_factory(
        report, XMLError, status=choices.VALIDATION_RESULT_FAILURE
    )
    disputed, impossible, _unanswered = [
        result_factory(report, XMLError, status=choices.VALIDATION_RESULT_WARNING)
        for _ in range(3)
    ]
    result_factory(report, XMLError, status=None)
    package_report = report_factory(ValidationReport)
    result_factory(
        package_report, PkgValidationResult, status=choices.VALIDATION_RESULT_WARNING
    )
    result_factory(
        report_factory(XMLInfoReport), XMLInfo, status=choices.VALIDATION_RESULT_WARNING
    )
    url = reverse(
        "wagtailsnippets_upload_package:inspect", args=[report_scope.package_1.pk]
    )

    response = client.get(url, headers={"Accept-Language": "en"})
    assert [
        row["unanswered"] for row in response.context["validation_response_rows"]
    ] == [1, 1, 3]
    assert response.context["pending_review_count"] == 1

    report.save_responses(
        {
            finding_to_fix.pk: choices.ER_REACTION_FIX,
            disputed.pk: choices.ER_REACTION_NOT_TO_FIX,
            impossible.pk: choices.ER_REACTION_IMPOSSIBLE_TO_FIX,
        },
        report_scope.company_user,
        complete_review=True,
    )

    assert client.get(url).context["pending_review_count"] == 0
    # Com erro crítico a revisão fica fechada: as respostas não se aplicam a ele.
    result_factory(report, XMLError, status=choices.VALIDATION_RESULT_CRITICAL)
    detail = client.get(url, {"tab": "validations"}, headers={"Accept-Language": "en"})
    html = detail.content.decode()
    assert "Validation summary" not in html
    assert "Package validation" in html and "Content validation" in html

    response = client.get(url, headers={"Accept-Language": "en"})
    assert response.status_code == 200
    assert [
        (
            row["finding"]["status"],
            row["finding"]["total"],
            row["answered"],
            row["unanswered"],
            row["response_applies"],
        )
        for row in response.context["validation_response_rows"]
    ] == [
        ("critical", 1, [0, 0, 0], 1, False),
        ("error", 1, [1, 0, 0], 0, True),
        ("ukn", 1, [0, 0, 0], 1, True),
        ("warning", 3, [0, 1, 1], 1, True),
    ]
    assert [
        (str(row["label"]), row["total"])
        for row in response.context["package_validation_rows"]
    ] == [("Warning", 1)]
    html = response.content.decode()
    assert html.index("Package validation summary</h2>") < html.index(
        "Content validation summary</h2>"
    )
    assert "Informational checks" not in html
    assert '<th scope="col">Unanswered</th>' in html
    assert html.count("Not applicable</span>") == 4
    for status in ("critical", "error", "warning"):
        assert f'class="validation-count validation-count-{status}"' in html


@pytest.mark.parametrize(
    "title", [None, '<b>Title</b> & <img src=x onerror="alert(1)">']
)
def test_document_identity_title_fallback_and_escape(report_scope, client, report_factory, title):
    package = report_scope.package_1
    package.name = "<img src=x onerror=alert(2)> & doc"
    package.journal = None
    package.issue = None
    package.article = None
    if title:
        package.article = Article.objects.create(creator=report_scope.superuser)
        ArticleTitle.objects.create(
            parent=package.article, text=title, creator=report_scope.superuser
        )

    package.save()
    report = report_factory(ValidationReport)
    client.force_login(report_scope.superuser)

    response = client.get(reverse("upload:package_validation_report", args=[report.pk]))
    identity = response.context["document_identity"]
    expected_title = "Title & " if title else package.name

    assert identity["title"] == expected_title
    assert identity["identifier"] == package.name
    assert identity["journal"] is None
    assert identity["issue"] is None
    assert identity["batch"] == package.pkg_zip.name
    html = response.content.decode()

    assert f"<h2>{escape(expected_title)}</h2>" in html
    assert "<img src=x" not in html
    assert "<b>Title</b>" not in html


def test_validation_value_formatting_preserves_empty_values_and_escapes_json():
    template = Template("{% load upload_tags %}{{ value|validation_value }}")

    assert template.render(Context({"value": None})) == gettext("Not provided")
    assert template.render(Context({"value": ""})) == gettext("Empty value")
    assert template.render(Context({"value": "a  b"})) == "a  b"

    html = template.render(Context({"value": {"tag": "<script>"}}))

    assert "&lt;script&gt;" in html
    assert "<script>" not in html


def test_summary_without_reviewable_rows_shows_the_validation_state(
    report_scope, client, report_factory, result_factory
):
    result_factory(
        report_factory(XMLInfoReport), XMLInfo, status=choices.VALIDATION_RESULT_WARNING
    )
    result_factory(
        report_factory(ValidationReport),
        PkgValidationResult,
        status=choices.VALIDATION_RESULT_INFO,
    )
    response = client.get(
        reverse("wagtailsnippets_upload_package:inspect", args=[report_scope.package_1.pk]),
        headers={"Accept-Language": "en"},
    )

    assert response.context["validation_response_rows"] == []
    assert response.context["package_validation_rows"] == []
    html = response.content.decode()
    assert "Warnings found" in html
    assert "Information" in html
    assert "No results available" not in html
