import math

from app.services.feedback_learning import compute_weighted_centroid, rule_matches_file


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
