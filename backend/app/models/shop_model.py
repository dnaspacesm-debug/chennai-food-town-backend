from datetime import date
from typing import Any, Literal, Optional

from pymongo import ASCENDING
from pymongo.database import Database

from ..utils.date_helpers import (
    calculate_agreement_expiry,
    compute_agreement_status,
    parse_date_value,
    utc_now,
)
from ..utils.parsers import parse_shop_numbers
from .common import ensure_index_if_missing, serialize_mongo_doc

SHOPS_COLLECTION = "shops"


def ensure_shop_indexes(db: Database) -> None:
    """Ensure indexes on the shops collection without conflicting on custom index names."""
    collection = db[SHOPS_COLLECTION]
    ensure_index_if_missing(collection, [("shop_name", ASCENDING)], unique=True)
    ensure_index_if_missing(collection, [("aliases", ASCENDING)])
    ensure_index_if_missing(collection, [("sno", ASCENDING)])


def compute_shop_agreement_fields(
    agreement_date_value: Any,
    reference_date: Optional[date] = None,
) -> tuple[Optional[str], Optional[str], Literal["Active", "Vacated"]]:
    """Return ISO agreement_date, 11-month expiry_date, and dynamic status."""
    parsed_start = parse_date_value(agreement_date_value)
    if parsed_start is None:
        return None, None, "Vacated"
    expiry = calculate_agreement_expiry(parsed_start)
    status = compute_agreement_status(expiry, reference_date=reference_date)
    return parsed_start.isoformat(), expiry.isoformat() if expiry else None, status


def build_shop_document(
    *,
    sno: Optional[int],
    shop_name: str,
    shop_numbers_raw: str,
    agreement_date: Any = None,
    gst_number: Optional[str] = None,
    owner_name: Optional[str] = None,
    owner_id_proof: Optional[str] = None,
    address: Optional[str] = None,
    contact_number: Optional[str] = None,
    email_id: Optional[str] = None,
    menu_highlights: Optional[str] = None,
    shop_size: Optional[str] = None,
    advance_amount: float = 0.0,
    fixed_rs_licensing_fee: float = 0.0,
    revenue_share_percent: float = 0.0,
    default_gst_licensing_fee: float = 0.0,
    default_maintenance: Optional[float] = None,
    aliases: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Construct a normalized MongoDB document for the shops collection."""
    now = utc_now()
    agreement_iso, expiry_iso, status = compute_shop_agreement_fields(agreement_date)
    cleaned_raw = (shop_numbers_raw or "").strip()

    return {
        "sno": sno,
        "shop_name": shop_name.strip(),
        "aliases": list(dict.fromkeys(aliases or [])),
        "shop_numbers_raw": cleaned_raw,
        "shop_numbers": parse_shop_numbers(cleaned_raw),
        "agreement_date": agreement_iso,
        "agreement_expiry_date": expiry_iso,
        "agreement_status": status,
        "gst_number": gst_number,
        "owner_name": owner_name,
        "owner_id_proof": owner_id_proof,
        "address": address,
        "contact_number": contact_number,
        "email_id": email_id,
        "menu_highlights": menu_highlights,
        "shop_size": shop_size,
        "advance_amount": round(float(advance_amount or 0.0), 2),
        "fixed_rs_licensing_fee": round(float(fixed_rs_licensing_fee or 0.0), 2),
        "revenue_share_percent": float(revenue_share_percent or 0.0),
        "default_gst_licensing_fee": round(float(default_gst_licensing_fee or 0.0), 2),
        "default_maintenance": (
            round(float(default_maintenance), 2)
            if default_maintenance is not None
            else None
        ),
        "custom_fields": {},
        "last_updated_fields": [],
        "last_updated_at": None,
        "created_at": now,
        "updated_at": now,
    }


def serialize_shop(
    doc: dict[str, Any],
    reference_date: Optional[date] = None,
) -> dict[str, Any]:
    """Serialize a shop document and dynamically refresh its agreement status."""
    serialized = serialize_mongo_doc(doc)
    agreement_iso, expiry_iso, status = compute_shop_agreement_fields(
        serialized.get("agreement_date"),
        reference_date=reference_date,
    )
    serialized["agreement_date"] = agreement_iso
    serialized["agreement_expiry_date"] = expiry_iso
    serialized["agreement_status"] = status
    serialized.setdefault("aliases", [])
    serialized.setdefault("shop_numbers_raw", "")
    serialized.setdefault("shop_numbers", [])
    serialized.setdefault("advance_amount", 0.0)
    serialized.setdefault("fixed_rs_licensing_fee", 0.0)
    serialized.setdefault("revenue_share_percent", 0.0)
    serialized.setdefault("default_gst_licensing_fee", 0.0)
    serialized.setdefault("default_maintenance", None)
    serialized.setdefault("custom_fields", {})
    serialized.setdefault("last_updated_fields", [])
    serialized.setdefault("last_updated_at", None)
    return serialized

