import calendar
import re
from typing import Any

from pymongo import ASCENDING
from pymongo.database import Database

from .common import ensure_index_if_missing, serialize_mongo_doc

MONTHLY_BILLS_COLLECTION = "monthly_bills"


def ensure_bill_indexes(db: Database) -> None:
    """Ensure compound indexes on monthly_bills."""
    collection = db[MONTHLY_BILLS_COLLECTION]
    ensure_index_if_missing(
        collection,
        [("shop_id", ASCENDING), ("billing_month", ASCENDING)],
        unique=True,
    )
    ensure_index_if_missing(
        collection,
        [("billing_month", ASCENDING), ("shop_id", ASCENDING)],
    )


def serialize_bill(doc: dict[str, Any]) -> dict[str, Any]:
    """Serialize a monthly_bills document for API responses."""
    serialized = serialize_mongo_doc(doc)
    serialized.setdefault("shop_numbers", [])
    serialized.setdefault("monthly_sales", 0.0)
    serialized.setdefault("fixed_rs_licensing_fee", 0.0)
    serialized.setdefault("revenue_share_percent", 0.0)
    serialized.setdefault("revenue_share_amount", 0.0)
    bm = str(serialized.get("billing_month") or "")
    m = re.fullmatch(r"(\d{4})-(\d{2})", bm.strip())
    default_days = calendar.monthrange(int(m.group(1)), int(m.group(2)))[1] if m else 30
    serialized.setdefault("total_days_in_month", default_days)
    serialized.setdefault("billed_days", serialized["total_days_in_month"])
    serialized.setdefault("prorated_rent", float(serialized.get("fixed_rs_licensing_fee", 0.0)))
    serialized.setdefault("effective_rent", float(serialized.get("rs_licensing_fee", 0.0)))
    serialized.setdefault("rs_licensing_fee", 0.0)
    serialized.setdefault("gst_licensing_fee", 0.0)
    serialized.setdefault("gst_18_percent", 0.0)
    serialized.setdefault("cash_amount", 0.0)
    serialized.setdefault("maintenance", None)
    serialized.setdefault("maintenance_missing_alert", False)
    serialized.setdefault("alert_message", None)
    serialized.setdefault("eb_charges", 0.0)
    serialized.setdefault("monthly_total", 0.0)
    serialized.setdefault("previous_outstandings", 0.0)
    serialized.setdefault("eb_paid_online", 0.0)
    serialized.setdefault("paid_acc_and_cash", 0.0)
    serialized.setdefault("paid_gst", 0.0)
    serialized.setdefault("total_balance", 0.0)
    serialized.setdefault("advance_50_alert_sent", False)
    serialized.setdefault("advance_50_alert_sent_at", None)
    return serialized

