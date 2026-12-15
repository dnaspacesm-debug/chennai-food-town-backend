from datetime import date, datetime, timezone
from typing import Any, Literal, Optional

from dateutil.relativedelta import relativedelta

AGREEMENT_DURATION_MONTHS = 11

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%d-%b-%Y",
    "%d-%B-%Y",
    "%d %b %Y",
    "%d %B %Y",
)


def utc_now() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def parse_date_value(value: Any) -> Optional[date]:
    """Parse a date, datetime, or common string representation into a date object."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value

    text = str(value).strip()
    if not text or text in {"-", "--", "N/A", "NA", "None"}:
        return None

    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass

    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def calculate_agreement_expiry(agreement_date: Optional[date]) -> Optional[date]:
    """Compute exact 11-month agreement expiry date from agreement start date."""
    if agreement_date is None:
        return None
    return agreement_date + relativedelta(months=AGREEMENT_DURATION_MONTHS)


def compute_agreement_status(
    agreement_expiry_date: Optional[date],
    reference_date: Optional[date] = None,
) -> Literal["Active", "Vacated"]:
    """Return 'Active' when reference_date <= expiry_date, otherwise 'Vacated'."""
    if agreement_expiry_date is None:
        return "Vacated"
    today = reference_date or date.today()
    return "Active" if today <= agreement_expiry_date else "Vacated"

