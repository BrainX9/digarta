"""Local comparison of correspondent names (0.6.0, ADR-0016)."""

from digarta.paperless.similarity import exact_key, match

KNOWN = [
    (1, "Musterbank AG"),
    (2, "Stadtwerke Musterstadt GmbH"),
    (3, "Müller & Söhne KG"),
    (4, "Hausverwaltung Beispiel"),
]


def test_exact_ignores_only_case_and_spacing() -> None:
    assert exact_key("  MUSTERBANK   ag ") == "musterbank ag"
    assert match("musterbank  AG", KNOWN).exact == 1


def test_legal_forms_punctuation_and_accents_make_it_similar_not_exact() -> None:
    found = match("Musterbank GmbH", KNOWN)
    assert (found.exact, found.similar) == (None, [1])
    assert match("Stadtwerke Musterstadt", KNOWN).similar == [2]
    assert match("Mueller und Soehne", KNOWN).similar == [3]  # spelled without umlauts
    assert match("Muller & Sohne", KNOWN).similar == [3]
    assert match("Hausverwaltung Beispiell", KNOWN).similar == [4]  # a typo


def test_unrelated_names_have_no_candidates() -> None:
    assert match("Finanzamt Musterstadt", KNOWN) == match("Finanzamt Musterstadt", [])
    assert match("AG", [(9, "GmbH")]).similar == []  # only legal forms: compared as they are
