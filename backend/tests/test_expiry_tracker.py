from datetime import date

from app.services.expiry_tracker import classify_urgency, extract_expiry_regex


def test_extracts_iso_and_dmy_expiry_dates() -> None:
    res1 = extract_expiry_regex(
        "passport_scan.pdf", "Republic Passport\nDate of Expiry: 15 Jun 2029\n"
    )
    assert res1 is not None
    assert res1["document_type"] == "PASSPORT"
    assert res1["expires_on"] == date(2029, 6, 15)

    res2 = extract_expiry_regex("car_insurance.pdf", "Auto Policy\nPolicy End: 2027-03-01")
    assert res2 is not None
    assert res2["document_type"] == "INSURANCE"
    assert res2["expires_on"] == date(2027, 3, 1)


def test_urgency_tiers() -> None:
    assert classify_urgency(-2) == "EXPIRED"
    assert classify_urgency(5) == "CRITICAL"
    assert classify_urgency(21) == "URGENT"
    assert classify_urgency(60) == "UPCOMING"
    assert classify_urgency(180) == "OK"
