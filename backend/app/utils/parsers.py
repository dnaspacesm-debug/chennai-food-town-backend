from datetime import date, datetime
import re
from typing import Any, Optional

_MONTH_NAME_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def safe_str(value: Any) -> Optional[str]:
    """Convert a cell or input value to a stripped string, returning None if empty."""
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def safe_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    """Safely parse an exact integer value (rejecting booleans and non-integral floats)."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        return default
    text = str(value).strip()
    if not text:
        return default
    if re.fullmatch(r"-?\d+(?:\.0+)?", text):
        return int(float(text))
    return default


def safe_float(value: Any, default: float = 0.0) -> float:
    """Safely parse a numeric cell/input into a float, returning default on failure."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("₹", "").replace("%", "")
    if not text or text in {"-", "--", "N/A", "NA", "None"}:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def safe_optional_float(value: Any) -> Optional[float]:
    """Safely parse a numeric cell/input into an Optional[float], returning None if blank."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("₹", "").replace("%", "")
    if not text or text in {"-", "--", "N/A", "NA", "None"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def normalize_percentage(value: Any, default: float = 0.0) -> float:
    """
    Normalize percentage values so Excel decimals (0.12) and percentage numbers (12.0 or '12%')
    both return percentage points (e.g., 12.0).
    """
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, str):
        text = value.strip()
        if not text or text in {"-", "--", "N/A", "NA", "None"}:
            return default
        has_percent_sign = "%" in text
        parsed = safe_float(text, default=default)
        if not has_percent_sign and 0 < parsed < 1.0:
            return round(parsed * 100.0, 4)
        return parsed

    parsed = safe_float(value, default=default)
    if 0 < parsed < 1.0:
        return round(parsed * 100.0, 4)
    return parsed


def clean_optional_billing_month(value: Optional[str]) -> Optional[str]:
    """Normalize Swagger UI 'string' placeholders or blank strings to None."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned or cleaned.lower() == "string":
        return None
    return cleaned


def normalize_shop_name(name: Optional[str]) -> str:
    """Normalize a shop name for case-insensitive and whitespace-insensitive matching."""
    if not name:
        return ""
    cleaned = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def parse_shop_numbers(raw: Optional[str]) -> list[str]:
    """
    Parse raw shop number strings into a normalized list of stall labels.

    Examples:
    - "Shop 1" -> ["Shop 1"]
    - "shop2'3" / "Shop 2'3" -> ["Shop 2", "Shop 3"]
    - "Shop 2, 3" / "Shop 2 & 3" -> ["Shop 2", "Shop 3"]
    """
    if raw is None:
        return []
    text = str(raw).strip()
    if not text:
        return []

    # Normalize curly apostrophes and 'and' conjunctions into delimiters
    normalized = text.replace("’", "'").replace("`", "'")
    normalized = re.sub(r"\band\b", ",", normalized, flags=re.IGNORECASE)
    parts = [p.strip() for p in re.split(r"[,&/;']+", normalized) if p.strip()]

    result: list[str] = []
    prefix = "Shop"

    for part in parts:
        match = re.match(r"^(shop|stall|unit)\s*[-:#]?\s*(\d+[a-zA-Z]?)$", part, re.IGNORECASE)
        if match:
            prefix = match.group(1).capitalize()
            label = f"{prefix} {match.group(2).upper() if match.group(2)[-1].isalpha() else match.group(2)}"
            if label not in result:
                result.append(label)
            continue

        num_match = re.fullmatch(r"(\d+[a-zA-Z]?)", part)
        if num_match:
            token = num_match.group(1)
            formatted_num = token.upper() if token[-1].isalpha() else token
            label = f"{prefix} {formatted_num}"
            if label not in result:
                result.append(label)
            continue

        cleaned = re.sub(r"\s+", " ", part).strip()
        if cleaned.lower().startswith("shop"):
            cleaned = re.sub(r"^shop\s*", "Shop ", cleaned, flags=re.IGNORECASE).strip()
        if cleaned and cleaned not in result:
            result.append(cleaned)

    return result


def normalize_billing_month(
    value: Any,
    default_year: Optional[int] = None,
) -> Optional[str]:
    """
    Normalize dates, sheet prefixes, or strings into 'YYYY-MM' format.

    Examples:
    - datetime(2026, 1, 1) -> '2026-01'
    - '2026-1' -> '2026-01'
    - 'Jan-2026' / 'January 2026' -> '2026-01'
    - 'Jan-Calculation' -> '<default_year>-01' (defaults to 2026 when unspecified)
    """
    if value is None:
        return None

    if isinstance(value, datetime):
        return f"{value.year:04d}-{value.month:02d}"
    if isinstance(value, date):
        return f"{value.year:04d}-{value.month:02d}"

    text = str(value).strip()
    if not text:
        return None

    # YYYY-MM or YYYY/M (exact or embedded in title/filename)
    ym_match = re.search(r"\b(\d{4})[-/](\d{1,2})(?:[-/]\d{1,2})?\b", text)
    if ym_match:
        year, month = int(ym_match.group(1)), int(ym_match.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"

    # DD-MM-YYYY or DD/MM/YYYY
    dmy_match = re.search(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{4})\b", text)
    if dmy_match:
        month, year = int(dmy_match.group(2)), int(dmy_match.group(3))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"

    # Month name + year (e.g. "Jan-2026", "April-25", "April'25", "Jan 26", "January-2026")
    my_match = re.search(r"([a-zA-Z]+)[-\s_'/]+(\d{2,4})", text)
    if my_match:
        month_num = _MONTH_NAME_MAP.get(my_match.group(1).lower())
        if month_num:
            year_val = int(my_match.group(2))
            if year_val < 100:
                year_val += 2000
            return f"{year_val:04d}-{month_num:02d}"

    # Year + month name (e.g. "2026-Jan")
    ym_text_match = re.search(r"(\d{4})[-\s_]+([a-zA-Z]+)", text)
    if ym_text_match:
        month_num = _MONTH_NAME_MAP.get(ym_text_match.group(2).lower())
        if month_num:
            return f"{int(ym_text_match.group(1)):04d}-{month_num:02d}"

    # Sheet name prefix like "Jan-Calculation"
    sheet_match = re.match(r"^([a-zA-Z]+)[-\s_]*calculation", text, re.IGNORECASE)
    if sheet_match:
        month_num = _MONTH_NAME_MAP.get(sheet_match.group(1).lower())
        if month_num:
            year_val = default_year or 2026
            return f"{year_val:04d}-{month_num:02d}"

    # Bare month name
    bare_month = _MONTH_NAME_MAP.get(text.lower())
    if bare_month:
        year_val = default_year or date.today().year
        return f"{year_val:04d}-{bare_month:02d}"

    return None


_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_PATTERN = re.compile(r"^(?:\+?91[\s-]?)?[6-9]\d{9}$")
_LANDLINE_OR_10_TO_12_PATTERN = re.compile(r"^0?\d{10,12}$")
_GSTIN_PATTERN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z]{1}[A-Z\d]{1}Z[A-Z\d]{1}$")
_SHOP_NUM_PATTERN = re.compile(
    r"^(?:(?:shop|stall|unit)\s*[-_:#]?\s*)?\d+[a-zA-Z]?$",
    re.IGNORECASE,
)


def normalize_compact_header(value: Any) -> str:
    """Normalize a column header by stripping all non-alphanumeric characters and lowercasing."""
    text = safe_str(value) or ""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def format_excel_cell_str(value: Any) -> Optional[str]:
    """Convert an Excel cell value to a clean string without trailing '.0' on whole numbers."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value).strip()
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+\.0+", text):
        return text.split(".", 1)[0]
    return text


def is_email_value(value: Any) -> bool:
    """Return True if value matches a standard email address pattern."""
    text = format_excel_cell_str(value)
    return bool(text and _EMAIL_PATTERN.fullmatch(text))


def is_phone_value(value: Any) -> bool:
    """Return True if value matches an Indian 10-12 digit mobile/landline number."""
    text = format_excel_cell_str(value)
    if not text:
        return False
    compact = re.sub(r"[\s()-]", "", text)
    if _PHONE_PATTERN.fullmatch(text) or _PHONE_PATTERN.fullmatch(compact):
        return True
    digits = re.sub(r"\D", "", compact)
    return bool(10 <= len(digits) <= 12 and _LANDLINE_OR_10_TO_12_PATTERN.fullmatch(digits))


def is_gstin_value(value: Any) -> bool:
    """Return True if value matches a 15-character Indian GSTIN."""
    text = format_excel_cell_str(value)
    if not text:
        return False
    return bool(_GSTIN_PATTERN.fullmatch(text.upper()))


def is_shop_number_value(value: Any) -> bool:
    """Return True if value looks like a shop/stall number (e.g. 'Shop 1', 'shop2', '1')."""
    text = format_excel_cell_str(value)
    if not text:
        return False
    return bool(_SHOP_NUM_PATTERN.fullmatch(text))
