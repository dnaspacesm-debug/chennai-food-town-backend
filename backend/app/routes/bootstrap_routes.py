from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, status
from pymongo import DESCENDING
from pymongo.database import Database

from ..database.connection import get_database
from ..middleware.rbac import get_current_user
from ..models.bill_model import MONTHLY_BILLS_COLLECTION
from ..schemas.auth_schema import UserPublic
from ..services.billing_service import (
    ADVANCE_ALERT_ROLES,
    evaluate_advance_threshold,
    get_bills_report,
    list_bills,
)
from ..services.eb_service import get_all_eb_readings_for_month
from ..services.excel_parser_service import get_upload_history
from ..services.shop_service import list_deleted_slots, list_shops

router = APIRouter(tags=["Bootstrap"])


@router.get("/bootstrap", status_code=status.HTTP_200_OK)
def bootstrap_endpoint(
    billing_month: Optional[str] = Query(default=None),
    month: Optional[str] = Query(default=None),
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Return user permissions, shops, bills, EB summary, upload history, and overview report in one round-trip."""
    target_month = billing_month or month
    perms = current_user.get("permissions", {})
    role = current_user.get("role", "")

    shops: list[dict[str, Any]] = []
    if perms.get("shops", "none") != "none":
        shops = list_shops(db)
        if role in ADVANCE_ALERT_ROLES and shops:
            bill_query: dict[str, Any] = {"billing_month": target_month} if target_month else {}
            latest_bills: dict[str, dict[str, Any]] = {}
            for b in db[MONTHLY_BILLS_COLLECTION].find(bill_query).sort("billing_month", DESCENDING):
                sid = str(b.get("shop_id") or "")
                if sid and sid not in latest_bills:
                    latest_bills[sid] = b
            for shop in shops:
                bill = latest_bills.get(shop["id"])
                if bill is not None:
                    info = evaluate_advance_threshold(shop, bill)
                    shop["exceeds_50_percent_advance"] = info["exceeds_50_percent_advance"]
                    shop["advance_50_threshold"] = info["advance_50_threshold"]
                    shop["advance_50_alert_sent"] = bool(bill.get("advance_50_alert_sent", False))

    bills: list[dict[str, Any]] = []
    if perms.get("billing", "none") != "none":
        bills = list_bills(db, billing_month=target_month, actor_role=role)

    eb_records: list[dict[str, Any]] = []
    if perms.get("eb", "none") != "none" and target_month:
        eb_records = get_all_eb_readings_for_month(db, billing_month=target_month)

    upload_history: Optional[dict[str, Any]] = None
    if perms.get("upload", "none") == "write":
        upload_history = get_upload_history(db)

    report: Optional[dict[str, Any]] = None
    if perms.get("overview", "none") != "none" and target_month:
        report = get_bills_report(db, mode="monthly", month=target_month)

    deleted_slots: list[dict[str, Any]] = []
    if perms.get("shops", "none") != "none":
        deleted_slots = list_deleted_slots(db)

    return {
        "user": UserPublic(**current_user).model_dump(),
        "permissions": perms,
        "all_roles_permissions": current_user.get("all_roles_permissions", {}),
        "shops": shops,
        "deleted_slots": deleted_slots,
        "bills": bills,
        "eb": eb_records,
        "upload_history": upload_history,
        "report": report,
    }
