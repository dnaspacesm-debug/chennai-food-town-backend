from datetime import date

from app.utils.date_helpers import calculate_agreement_expiry, compute_agreement_status
from app.utils.parsers import (
    clean_optional_billing_month,
    normalize_billing_month,
    normalize_percentage,
    parse_shop_numbers,
)


def test_parse_shop_numbers_variants() -> None:
    assert parse_shop_numbers("Shop 1") == ["Shop 1"]
    assert parse_shop_numbers("shop2'3") == ["Shop 2", "Shop 3"]
    assert parse_shop_numbers("Shop 2'3") == ["Shop 2", "Shop 3"]
    assert parse_shop_numbers("Shop 2, 3") == ["Shop 2", "Shop 3"]
    assert parse_shop_numbers("Shop 2 & 3") == ["Shop 2", "Shop 3"]
    assert parse_shop_numbers(None) == []
    assert parse_shop_numbers("   ") == []


def test_eleven_month_agreement_expiry_and_status_boundaries() -> None:
    start = date(2025, 3, 31)
    expiry = calculate_agreement_expiry(start)
    # 11 months after 2025-03-31 clamps cleanly to 2026-02-28
    assert expiry == date(2026, 2, 28)

    assert compute_agreement_status(expiry, reference_date=date(2026, 2, 28)) == "Active"
    assert compute_agreement_status(expiry, reference_date=date(2026, 3, 1)) == "Vacated"
    assert compute_agreement_status(None, reference_date=date(2026, 1, 1)) == "Vacated"


def test_percentage_and_billing_month_normalization() -> None:
    assert normalize_percentage(0.12) == 12.0
    assert normalize_percentage(0.10) == 10.0
    assert normalize_percentage("10%") == 10.0
    assert normalize_percentage(15.0) == 15.0

    assert clean_optional_billing_month("string") is None
    assert clean_optional_billing_month("STRING") is None
    assert clean_optional_billing_month("  ") is None
    assert clean_optional_billing_month("2026-01") == "2026-01"

    assert normalize_billing_month("Jan-Calculation") == "2026-01"
    assert normalize_billing_month("2026-1") == "2026-01"

