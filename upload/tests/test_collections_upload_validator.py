"""
Regras de validação / aceitação de cada coleção do pacote
(CollectionsUploadValidator): a coleção que exige correção não impede as
demais; a publicação automática e a aprovação manual são decididas por
coleção.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from collection.models import Collection
from upload import choices
from upload.models import CollectionsUploadValidator, UploadValidator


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


def _rule(acron, publication_rule, **kwargs):
    return UploadValidator(
        collection=Collection(acron=acron),
        publication_rule=publication_rule,
        **kwargs,
    )


def _rules():
    scl = _rule("scl", choices.FLEXIBLE_AUTO_PUBLICATION)
    psi = _rule("psi", choices.STRICT_AUTO_PUBLICATION)
    arg = _rule("arg", choices.MANUAL_PUBLICATION)
    return CollectionsUploadValidator([arg, psi, scl]), scl, psi, arg


def test_status_is_the_most_favorable_among_the_collections():
    rules, scl, psi, arg = _rules()
    package = _package()

    assert (
        psi.get_pos_validation_status(package)
        == choices.PACKAGE_STATUS_PENDING_CORRECTION
    )
    assert (
        scl.get_pos_validation_status(package)
        == choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS
    )
    assert (
        rules.get_pos_validation_status(package)
        == choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS
    )


def test_blocking_errors_block_all_the_collections():
    rules, *_ = _rules()
    package = _package(blocking_errors=1)

    assert (
        rules.get_pos_validation_status(package)
        == choices.PACKAGE_STATUS_PENDING_CORRECTION
    )
    assert (
        rules.get_pos_validation_status(
            package, blocking_error_status=choices.PACKAGE_STATUS_UNEXPECTED
        )
        == choices.PACKAGE_STATUS_UNEXPECTED
    )
    assert rules.get_automatic_publication_collections(package) == []


def test_automatic_publication_is_decided_by_collection():
    rules, scl, psi, arg = _rules()
    package = _package()

    assert rules.get_automatic_publication_collections(package) == [scl.collection]
    assert rules.can_publish_automatically(package)
    assert rules.is_acceptable_package(package)


def test_package_without_errors_is_published_automatically_in_strict_collection():
    rules, scl, psi, arg = _rules()
    package = _package(
        has_errors=0,
        xml_errors_percentage=Decimal("0"),
        xml_warnings_percentage=Decimal("0"),
    )

    assert (
        rules.get_pos_validation_status(package)
        == choices.PACKAGE_STATUS_READY_TO_PREVIEW
    )
    assert rules.get_automatic_publication_collections(package) == [
        psi.collection,
        scl.collection,
    ]


def test_decisions_of_each_collection():
    rules, *_ = _rules()

    decisions = rules.get_decisions(_package())

    assert decisions["scl"]["status"] == choices.PACKAGE_STATUS_VALIDATED_WITH_ERRORS
    assert decisions["scl"]["automatic_publication"] is True
    assert decisions["psi"]["status"] == choices.PACKAGE_STATUS_PENDING_CORRECTION
    assert decisions["psi"]["automatic_publication"] is False
    assert decisions["arg"]["publication_rule"] == choices.MANUAL_PUBLICATION
    assert decisions["arg"]["automatic_publication"] is False
    assert decisions["scl"]["manual_publication"] is True
    assert decisions["psi"]["manual_publication"] is False
    assert decisions["arg"]["manual_publication"] is True


def test_manual_publication_is_decided_by_collection():
    rules, scl, psi, arg = _rules()

    # psi (estrita) exige a correção; arg (manual) e scl aceitam o pacote
    assert rules.get_manual_publication_collections(_package()) == [
        arg.collection,
        scl.collection,
    ]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"blocking_errors": 1},
        {"is_validation_finished": False},
        {"numbers": {}},
        # acima do limite de erros (50%)
        {"xml_errors_percentage": Decimal("60")},
    ],
)
def test_manual_publication_is_refused_by_all_the_collections(kwargs):
    rules, *_ = _rules()

    assert rules.get_manual_publication_collections(_package(**kwargs)) == []


def test_critical_errors_follow_the_decision_of_each_collection():
    scl = _rule(
        "scl",
        choices.FLEXIBLE_AUTO_PUBLICATION,
        decision_for_critical_errors=choices.PACKAGE_STATUS_PENDING_CORRECTION,
    )
    arg = _rule("arg", choices.MANUAL_PUBLICATION)
    rules = CollectionsUploadValidator([arg, scl])

    assert rules.get_manual_publication_collections(
        _package(critical_errors=1)
    ) == [arg.collection]


def test_validation_params_of_all_collections():
    first = _rule("arg", choices.MANUAL_PUBLICATION, validation_params={"a": 1, "b": 1})
    second = _rule("scl", choices.MANUAL_PUBLICATION, validation_params={"b": 2, "c": 2})
    rules = CollectionsUploadValidator([first, second])

    # para o mesmo parâmetro, prevalece o da 1ª coleção
    assert rules.validation_params == {"a": 1, "b": 1, "c": 2}
    assert rules.has_many_collections
    assert rules.collections == [first.collection, second.collection]


def test_without_collections_uses_the_manual_publication():
    rules = CollectionsUploadValidator.for_collections([])

    [rule] = rules.validators
    assert rule.publication_rule == choices.MANUAL_PUBLICATION
    assert not rules.has_many_collections
    assert rules.get_automatic_publication_collections(_package()) == []
