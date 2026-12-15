from typing import Any, Literal, Optional
import uuid

from pymongo import ASCENDING
from pymongo.database import Database

from ..utils.date_helpers import utc_now
from .common import ensure_index_if_missing, serialize_mongo_doc

EB_READINGS_COLLECTION = "eb_readings"
DEFAULT_UNIT_RATE = 14.5


def ensure_eb_indexes(db: Database) -> None:
    """Ensure compound indexes on eb_readings."""
    collection = db[EB_READINGS_COLLECTION]
    ensure_index_if_missing(
        collection,
        [("shop_id", ASCENDING), ("billing_month", ASCENDING)],
        unique=True,
    )
    ensure_index_if_missing(
        collection,
        [("billing_month", ASCENDING), ("shop_id", ASCENDING)],
    )


def generate_sub_meter_id() -> str:
    """Generate a short unique identifier for a dynamic sub-meter."""
    return f"sub_{uuid.uuid4().hex[:8]}"


def compute_meter_entry(
    *,
    meter_id: str,
    meter_name: str,
    meter_type: Literal["main", "sub"],
    previous_reading: float,
    current_reading: float,
    unit_rate: float = DEFAULT_UNIT_RATE,
) -> dict[str, Any]:
    """Calculate units and billed amount for a single electricity meter."""
    prev_val = round(float(previous_reading), 2)
    curr_val = round(float(current_reading), 2)
    rate_val = round(float(unit_rate), 4)
    units = round(max(0.0, curr_val - prev_val), 2)
    amount = round(units * rate_val, 2)
    return {
        "meter_id": meter_id,
        "meter_name": meter_name.strip(),
        "meter_type": meter_type,
        "previous_reading": prev_val,
        "current_reading": curr_val,
        "units": units,
        "unit_rate": rate_val,
        "amount": amount,
    }


def summarize_eb_meters(meters: list[dict[str, Any]]) -> tuple[float, float]:
    """Return (total_units, total_eb_charges) summed across all meters."""
    total_units = round(sum(float(m.get("units", 0.0)) for m in meters), 2)
    total_charges = round(sum(float(m.get("amount", 0.0)) for m in meters), 2)
    return total_units, total_charges


def build_eb_document(
    *,
    shop_id: str,
    shop_name: str,
    billing_month: str,
    meters: list[dict[str, Any]],
    unit_rate: float = DEFAULT_UNIT_RATE,
    reading_date: Optional[str] = None,
) -> dict[str, Any]:
    """Construct a normalized MongoDB document for the eb_readings collection."""
    now = utc_now()
    total_units, total_charges = summarize_eb_meters(meters)
    return {
        "shop_id": shop_id,
        "shop_name": shop_name,
        "billing_month": billing_month,
        "reading_date": reading_date,
        "meters": meters,
        "total_units": total_units,
        "unit_rate": round(float(unit_rate), 4),
        "total_eb_charges": total_charges,
        "created_at": now,
        "updated_at": now,
    }


def serialize_eb_reading(doc: dict[str, Any]) -> dict[str, Any]:
    """Serialize an eb_readings document for API responses."""
    return serialize_mongo_doc(doc)

