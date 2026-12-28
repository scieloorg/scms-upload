from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import pytest
from django.contrib.auth import get_user_model
from lxml import etree
from packtools.sps.validation import xml_validations
from packtools.sps.validation.xml_validator_rules import get_default_rules

from collection.models import Language
from issue.models import Issue
from journal.models import Journal, JournalSection
from upload import choices, flow_checks
from upload.models import Package
from upload.publication_results import PUBLICATION_FAILED
from upload.validation.xml_data_checker import XMLDataChecker


@pytest.mark.django_db
@pytest.mark.parametrize("registered", [True, False])
def test_packtools_checks_issue_and_section_against_registered_journal(registered):
    user = get_user_model().objects.create_user(username="depositor")
    journal = Journal.objects.create(
        creator=user,
        short_title="Test J.",
        nlm_title="Test J" if registered else None,
        license_code="BY",
    )
    issue = Issue.objects.create(creator=user, journal=journal, volume="12", number="1")
    language, _ = Language.objects.get_or_create(code2="en", defaults={"creator": user})
    JournalSection.objects.create(
        creator=user,
        parent=journal,
        language=language,
        text="Research",
        code="research",
    )
    other_journal = Journal.objects.create(creator=user)
    Issue.objects.create(creator=user, journal=other_journal, volume="99", number="1")
    JournalSection.objects.create(
        creator=user,
        parent=other_journal,
        language=language,
        text="Other",
        code="other",
    )
    xml = etree.fromstring(
        b"""<article xml:lang="en" article-type="research-article"
          xmlns:xlink="http://www.w3.org/1999/xlink">
          <front>
            <journal-meta>
              <journal-id journal-id-type="nlm-ta">Test J</journal-id>
              <journal-title-group><journal-title>Test Journal</journal-title></journal-title-group>
            </journal-meta>
            <article-meta>
              <article-categories><subj-group subj-group-type="heading">
                <subject>Research</subject>
              </subj-group></article-categories>
              <title-group><article-title>A study of plants</article-title></title-group>
              <volume>12</volume><issue>1</issue>
              <permissions><license xlink:href="https://creativecommons.org/licenses/by/4.0/"/></permissions>
            </article-meta>
          </front>
        </article>"""
    )
    if not registered:
        xml.find(".//volume").text = "99"
        xml.find(".//subject").text = "Other"
    package = SimpleNamespace(creator=None, xml_with_pre=Mock(xmltree=xml, xmlpre=""))
    checker = XMLDataChecker(package, journal, issue)
    params = get_default_rules()
    params.update(checker.params)

    results = list(xml_validations.validate_bibliographic_strip(xml, params))
    results += list(xml_validations.validate_article_toc_sections(xml, params))
    checked = {
        item["title"]: item
        for item in results
        if item and item["title"] in ("registered issue", "registered table of contents section")
    }

    assert set(checked) == {"registered issue", "registered table of contents section"}
    assert all((item["response"] == "OK") == registered for item in checked.values())
    section = checked["registered table of contents section"]
    assert checker.get_catalog_field("subject", section) == "toc_sections"
    assert checker.get_catalog_field(
        "bibliographic strip", checked["registered issue"]
    ) == "issues"
    checker.params["article_toc_section_rules"] = {"toc_sections": {"en": ["Other"]}}
    assert not checker.get_catalog_field("subject", section)
    assert checker.params["journal_data"]["abbrev_journal_title"] == journal.short_title
    assert ("nlm_journal_title" in checker.params["journal_data"]) == registered

    journal_findings = list(xml_validations.validate_journal_meta(xml, params))
    missing_abbreviation = next(
        finding
        for finding in journal_findings
        if finding and finding["title"] == "abbrev-journal-title"
    )
    assert checker.get_catalog_field("journal-meta", missing_abbreviation) is None

    license_results = list(xml_validations.validate_permissions(xml, params))

    assert any(
        item
        and item["title"] == "license code"
        and item["response"] == "OK"
        for item in license_results
    )
    journal.license_code = None
    checker_without_license = XMLDataChecker(package, journal, issue)
    params.update(checker_without_license.params)
    unchecked = next(
        item
        for item in xml_validations.validate_permissions(xml, params)
        if item and item["title"] == "license code"
    )
    assert not checker_without_license.get_catalog_field(
        "permissions", unchecked
    )


@pytest.mark.parametrize(
    "group, title, catalog_field",
    [
        ("permissions", "license code", "license_code"),
        ("journal-meta", "publisher-name value", "publisher_name_list"),
    ],
)
def test_catalog_divergence_blocks_publication(report_scope, group, title, catalog_field):
    package = report_scope.package_1
    package.journal.license_code = "BY"
    document = Mock(xmltree=etree.Element("article"), xmlpre="")
    with (
        patch.object(Package, "xml_with_pre", document),
        patch.object(
            Journal, "publisher_names", new_callable=PropertyMock,
            return_value=["Registered publisher"],
        ),
    ):
        checker = XMLDataChecker(package, package.journal, None)

    finding = checker._handle_result(group, {"response": "WARNING", "title": title}, 0)
    package.calculate_validation_numbers()
    assert finding.status == choices.VALIDATION_RESULT_BLOCKING
    assert finding.data["catalog_field"] == catalog_field
    assert finding.reaction == choices.ER_REACTION_FIX
    assert package.blocking_errors == 1

    publish = Mock()
    package.publish(package.creator, publish, website_kind="PUBLIC", api_data={})
    publish.assert_not_called()

    package.status = choices.PACKAGE_STATUS_READY_TO_PUBLISH
    assert flow_checks.get_publication_retry(
        package, situations={flow_checks.PUBLIC: {"state": PUBLICATION_FAILED}}
    ) is None

    package.status = choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS
    package.save(update_fields=["status"])
    assert package.finish_deposit(task_upload_workflow_publish_article=None)
    assert package.status == choices.PACKAGE_STATUS_PENDING_CORRECTION
    assert not package.has_interrupted_reception
