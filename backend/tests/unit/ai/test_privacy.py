"""The privacy policy (0.5.0, ADR-0014): all nine combinations and the fail-safe cases."""

import pytest

from digarta.ai import privacy
from digarta.ai.privacy import Denial, PrivacyClass

ALLOWED = {(1, 1), (1, 2), (1, 3), (2, 2), (2, 3), (3, 3)}


@pytest.mark.parametrize("model_class", [1, 2, 3])
@pytest.mark.parametrize("document_class", [1, 2, 3])
def test_matrix(model_class: int, document_class: int) -> None:
    expected = None if (model_class, document_class) in ALLOWED else Denial.PRIVACY_CLASS
    assert privacy.decide(model_class, document_class) == expected


@pytest.mark.parametrize("model_class", [None, 0, 4, -1, "1", True, 1.0])
def test_unclassified_or_invalid_models_get_nothing(model_class: object) -> None:
    for document_class in (1, 2, 3):
        assert privacy.decide(model_class, document_class) is Denial.MODEL_UNCLASSIFIED


@pytest.mark.parametrize("document_class", [None, 0, 4, "3", False])
def test_unknown_data_counts_as_strict(document_class: object) -> None:
    assert privacy.decide(1, document_class) is None
    assert privacy.decide(2, document_class) is Denial.PRIVACY_CLASS
    assert privacy.decide(3, document_class) is Denial.PRIVACY_CLASS


def test_combined_data_needs_the_strictest_class() -> None:
    assert privacy.effective(1, 2, 3) is PrivacyClass.STRICT
    assert privacy.effective(2, 3) is PrivacyClass.MEDIUM
    assert privacy.effective(3) is PrivacyClass.LOW
    assert privacy.effective() is PrivacyClass.STRICT
    assert privacy.effective(3, None) is PrivacyClass.STRICT
    assert privacy.decide(3, 2, 3) is Denial.PRIVACY_CLASS
    assert privacy.decide(2, 2, 3) is None
