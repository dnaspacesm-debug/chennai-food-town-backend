from pymongo import ASCENDING, DESCENDING
from pymongo.database import Database

from ..models.common import ensure_index_if_missing

SHOPS_COLLECTION = "shops"
EB_READINGS_COLLECTION = "eb_readings"
MONTHLY_BILLS_COLLECTION = "monthly_bills"
UPLOAD_HISTORY_COLLECTION = "upload_history"
BILL_REVISIONS_COLLECTION = "bill_revisions"
AUDIT_LOGS_COLLECTION = "audit_logs"


def ensure_upload_history_indexes(db: Database) -> None:
    """Ensure descending index on uploaded_at in upload_history."""
    collection = db[UPLOAD_HISTORY_COLLECTION]
    ensure_index_if_missing(collection, [("uploaded_at", DESCENDING)])


def ensure_bill_revision_indexes(db: Database) -> None:
    """Ensure unique (shop_id, billing_month) and bill_id indexes in bill_revisions."""
    collection = db[BILL_REVISIONS_COLLECTION]
    ensure_index_if_missing(
        collection,
        [("shop_id", ASCENDING), ("billing_month", ASCENDING)],
        unique=True,
    )
    ensure_index_if_missing(collection, [("bill_id", ASCENDING)])

