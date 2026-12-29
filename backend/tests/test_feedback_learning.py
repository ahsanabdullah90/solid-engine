import math

from app.db.models_rules import SmartRule
from app.modules.rules.feedback_learning import (
    compute_weighted_centroid,
    find_first_matching_rule,
    name_words,
    rule_matches_file,
)


def test_weighted_centroid_is_l2_normalized() -> None:
    centroid = compute_weighted_centroid([([1.0, 0.0], 2.0), ([0.0, 1.0], 1.0)])
    assert centroid is not None
    norm = math.sqrt(sum(v * v for v in centroid))
    assert abs(norm - 1.0) < 1e-5
    assert centroid[0] > centroid[1]  # Higher weight on first vector


def test_rule_matches_path_glob_and_keywords() -> None:
    assert rule_matches_file(
        path_prefix="D:\\Projects\\Alpha",
        filename_glob="*invoice*",
        ext=".pdf",
        keyword_any=["acme", "retainer"],
        full_path="D:/Projects/Alpha/docs/acme_invoice_nov.pdf",
        filename="acme_invoice_nov.pdf",
        file_ext=".pdf",
        preview="Monthly retainer for ACME Corp",
    )
    assert not rule_matches_file(
        path_prefix="D:\\Projects\\Alpha",
        filename_glob="*invoice*",
        ext=".pdf",
        keyword_any=["acme"],
        full_path="D:/Projects/Beta/acme_invoice_nov.pdf",
        filename="acme_invoice_nov.pdf",
        file_ext=".pdf",
        preview="ACME",
    )


def test_name_words_ignore_numbers_dates_and_generic_words() -> None:
    assert name_words("Scan_2026-03-14 final copy (2).pdf") == set()
    assert name_words("IMG_20260314.jpg") == set()
    assert name_words("WhatsApp Image 2026-03-14.jpg") == set()
    assert name_words("AcmeInvoice_March_v2.pdf") == {"acme", "invoice"}


def _rule(**values) -> SmartRule:
    return SmartRule(path_prefix="C:/Users/me/Downloads", ext=".pdf", **values)


def _match(rule: SmartRule, filename: str) -> bool:
    found = find_first_matching_rule(
        [rule],
        full_path=f"C:/Users/me/Downloads/{filename}",
        filename=filename,
        ext=".pdf",
        preview="invoice",
    )
    return found is not None


def test_learned_rule_needs_every_shared_word_in_the_filename() -> None:
    rule = _rule(created_from_feedback=True, keyword_any=["acme", "invoice"])
    assert _match(rule, "Invoice 7 Acme.pdf")
    assert not _match(rule, "acme contract.pdf")
    assert not _match(rule, "holiday.pdf")  # "invoice" in the text is not enough
    assert not _match(rule, "acmeinvoices.pdf")  # whole words only


def test_old_broad_learned_rule_no_longer_matches() -> None:
    assert not _match(_rule(created_from_feedback=True, keyword_any=[]), "anything.pdf")
    assert _match(_rule(created_from_feedback=False, keyword_any=[]), "anything.pdf")
