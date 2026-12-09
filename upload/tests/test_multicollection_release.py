"""
Liberação do artigo em mais de uma coleção (UploadSetting.multicollection_release):
em cada coleção cujas regras permitem a publicação automática ou somente
quando as regras de todas as coleções a permitem. Em ambos os casos, a
aprovação manual pode publicar o artigo, como exceção, nas coleções cujas
regras aceitam o pacote.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from collection.models import Collection
from upload import choices
from upload.models import CollectionsUploadValidator, UploadSetting, UploadValidator

BY_COLLECTION = choices.RELEASE_BY_COLLECTION
ALL_COLLECTIONS = choices.RELEASE_WHEN_ALL_COLLECTIONS_APPROVE


def _package(**kwargs):
    data = dict(
        numbers={"total_validations": 10},
        blocking_errors=0,
        critical_errors=0,
        has_errors=1,
        is_validation_finished=True,
        is_error_review_finished=False,
        xml_errors_percentage=Decimal("10"),
        xml_warnings_percentage=Decimal("10"),
        declared_impossible_to_fix_percentage=Decimal("0"),
    )
    data.update(kwargs)
    return SimpleNamespace(**data)


def _rules(release, psi_rule=choices.STRICT_AUTO_PUBLICATION):
    scl = UploadValidator(
        collection=Collection(acron="scl"),
        publication_rule=choices.FLEXIBLE_AUTO_PUBLICATION,
    )
    psi = UploadValidator(collection=Collection(acron="psi"), publication_rule=psi_rule)
    return CollectionsUploadValidator([psi, scl], release=release), scl, psi


def test_release_by_collection_is_the_default():
    rules, scl, psi = _rules(release=None)

    assert rules.release == BY_COLLECTION
    assert rules.get_automatic_publication_collections(_package()) == [
        scl.collection
    ]


def test_release_waits_for_the_approval_of_all_the_collections():
    # psi (estrita) não aceita os erros; scl (flexível) aceita
    rules, scl, psi = _rules(ALL_COLLECTIONS)
    package = _package()

    assert rules.get_automatic_publication_collections(package) == []
    assert not rules.can_publish_automatically(package)
    # a decisão de cada coleção continua registrada
    decisions = rules.get_decisions(package)
    assert decisions["scl"]["automatic_publication"]
    assert not decisions["psi"]["automatic_publication"]


def test_release_when_all_the_collections_approve():
    rules, scl, psi = _rules(ALL_COLLECTIONS)
    package = _package(
        has_errors=0,
        xml_errors_percentage=Decimal("0"),
        xml_warnings_percentage=Decimal("0"),
    )

    assert rules.get_automatic_publication_collections(package) == [
        psi.collection,
        scl.collection,
    ]


@pytest.mark.parametrize("release", [BY_COLLECTION, ALL_COLLECTIONS])
def test_manual_approval_is_the_exception_in_the_collections_that_accept(release):
    rules, scl, psi = _rules(release, psi_rule=choices.MANUAL_PUBLICATION)
    package = _package()

    if release == ALL_COLLECTIONS:
        assert rules.get_automatic_publication_collections(package) == []
    assert rules.get_manual_publication_collections(package) == [
        psi.collection,
        scl.collection,
    ]

    # a exceção respeita as regras: psi (estrita) não aceita os erros
    rules, scl, psi = _rules(release)
    assert rules.get_manual_publication_collections(package) == [scl.collection]


def test_single_collection_ignores_the_release():
    scl = UploadValidator(
        collection=Collection(acron="scl"),
        publication_rule=choices.FLEXIBLE_AUTO_PUBLICATION,
    )
    rules = CollectionsUploadValidator([scl], release=ALL_COLLECTIONS)

    assert rules.get_automatic_publication_collections(_package()) == [
        scl.collection
    ]


@pytest.mark.django_db
def test_collections_validator_uses_the_configured_release(admin_user):
    collections = [
        Collection.objects.create(creator=admin_user, acron=acron)
        for acron in ("psi", "scl")
    ]

    assert CollectionsUploadValidator.for_collections(collections).release == (
        BY_COLLECTION
    )

    setting = UploadSetting.load()
    setting.multicollection_release = ALL_COLLECTIONS
    setting.save()

    assert CollectionsUploadValidator.for_collections(collections).release == (
        ALL_COLLECTIONS
    )
