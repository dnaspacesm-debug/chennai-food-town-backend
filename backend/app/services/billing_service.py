import calendar
from datetime import date
import re
from typing import Any, Optional

from fastapi import BackgroundTasks
from pymongo import ASCENDING
from pymongo.database import Database

from ..database.collections import (
    BILL_REVISIONS_COLLECTION,
    ensure_bill_revision_indexes,
)
from ..models.bill_model import MONTHLY_BILLS_COLLECTION, ensure_bill_indexes, serialize_bill
from ..models.common import parse_object_id
from ..models.eb_model import EB_READINGS_COLLECTION
from ..models.shop_model import SHOPS_COLLECTION
from ..schemas.bill_schema import BillUpdateRequest
from ..utils.date_helpers import utc_now
from ..utils.parsers import (
    clean_optional_billing_month,
    normalize_billing_month,
    normalize_shop_name,
)
from .email_service import send_advance_threshold_alert_email
from .exceptions import ResourceNotFoundError, ValidationError
from .shop_service import get_shop_by_id, list_shops

ADVANCE_ALERT_ROLES = {"Owner", "Manager"}


def evaluate_advance_threshold(
    shop: Optional[dict[str, Any]],
    bill: dict[str, Any],
) -> dict[str, Any]:
    """Check whether pending balance exceeds 50% of the shop's Security Advance."""
    advance_amount = float(
        (shop or {}).get("advance_amount")
        or (shop or {}).get("security_deposit")
        or 0.0
    )
    pending_amount = float(
        bill.get("total_balance")
        or bill.get("pending_amount")
        or bill.get("balance_due")
        or 0.0
    )
    advance_50_threshold = round(advance_amount * 0.50, 2)
    exceeds = (advance_amount > 0.0) and (pending_amount > advance_50_threshold)
    return {
        "advance_amount": advance_amount,
        "advance_50_threshold": advance_50_threshold,
        "exceeds_50_percent_advance": exceeds,
    }


def _apply_advance_alert_fields(
    bill_dict: dict[str, Any],
    shop: Optional[dict[str, Any]],
    actor_role: Optional[str] = None,
) -> dict[str, Any]:
    """Attach >50% advance metadata ONLY for Owner and Manager roles."""
    if actor_role in ADVANCE_ALERT_ROLES:
        info = evaluate_advance_threshold(shop, bill_dict)
        bill_dict["advance_amount"] = info["advance_amount"]
        bill_dict["advance_50_threshold"] = info["advance_50_threshold"]
        bill_dict["exceeds_50_percent_advance"] = info["exceeds_50_percent_advance"]
        bill_dict["advance_50_alert_sent"] = bool(bill_dict.get("advance_50_alert_sent", False))
        bill_dict["advance_50_alert_sent_at"] = bill_dict.get("advance_50_alert_sent_at")
    else:
        bill_dict["advance_amount"] = 0.0
        bill_dict["advance_50_threshold"] = 0.0
        bill_dict["exceeds_50_percent_advance"] = False
        bill_dict["advance_50_alert_sent"] = False
        bill_dict["advance_50_alert_sent_at"] = None
    return bill_dict


def check_and_notify_advance_threshold(
    db: Database,
    shop: Optional[dict[str, Any]],
    bill: dict[str, Any],
    background_tasks: Optional[BackgroundTasks] = None,
) -> dict[str, Any]:
    """Evaluate >50% advance threshold and dispatch one-time SMTP email if exceeded."""
    info = evaluate_advance_threshold(shop, bill)
    if (
        shop is not None
        and info["exceeds_50_percent_advance"]
        and not bill.get("advance_50_alert_sent")
        and (shop.get("email_id") or "").strip()
    ):
        if background_tasks is not None:
            background_tasks.add_task(send_advance_threshold_alert_email, db, shop, bill, info)
        else:
            send_advance_threshold_alert_email(db, shop, bill, info)
    return info


def get_days_in_month(billing_month: str) -> int:
    """Return exact calendar day count for YYYY-MM (default 30 if unparseable)."""
    match = re.fullmatch(r"(\d{4})-(\d{2})", (billing_month or "").strip())
    if not match:
        return 30
    return calendar.monthrange(int(match.group(1)), int(match.group(2)))[1]


def calculate_monthly_bill_fields(
    *,
    shop_name: str,
    billing_month: str,
    monthly_sales: float = 0.0,
    fixed_rs_licensing_fee: float = 0.0,
    revenue_share_percent: float = 0.0,
    gst_licensing_fee: float = 0.0,
    maintenance: Optional[float] = None,
    eb_charges: float = 0.0,
    previous_outstandings: float = 0.0,
    eb_paid_online: float = 0.0,
    paid_acc_and_cash: float = 0.0,
    paid_gst: float = 0.0,
    rs_licensing_fee_override: Optional[float] = None,
    billed_days: Optional[int] = None,
) -> dict[str, Any]:
    """
    Pure calculation helper implementing pro-rated RS/Revenue-Share billing,
    GST/Cash split, missing-maintenance popup alerts, monthly total, and ledger balance formulas.
    """
    total_days_in_month = get_days_in_month(billing_month)
    if billed_days is None:
        effective_billed_days = total_days_in_month
    else:
        effective_billed_days = int(billed_days)
        if effective_billed_days < 1 or effective_billed_days > total_days_in_month:
            raise ValueError(
                f"billed_days ({effective_billed_days}) must be between 1 and {total_days_in_month} for {billing_month}."
            )

    sales_val = round(float(monthly_sales or 0.0), 2)
    fixed_rs = round(float(fixed_rs_licensing_fee or 0.0), 2)
    prorated_rent = (
        round((fixed_rs / total_days_in_month) * effective_billed_days, 2)
        if effective_billed_days < total_days_in_month
        else fixed_rs
    )
    rev_pct = float(revenue_share_percent or 0.0)
    revenue_share_amount = round(sales_val * (rev_pct / 100.0), 2)

    if rs_licensing_fee_override is not None:
        rs_licensing_fee = round(float(rs_licensing_fee_override), 2)
    elif sales_val > 0 and revenue_share_amount > prorated_rent:
        rs_licensing_fee = revenue_share_amount
    else:
        rs_licensing_fee = prorated_rent

    gst_fee = round(float(gst_licensing_fee or 0.0), 2)
    gst_18_percent = round(gst_fee * 0.18, 2)
    cash_amount = round(rs_licensing_fee - gst_fee, 2)

    maint_val = round(float(maintenance), 2) if maintenance is not None else None
    maintenance_missing_alert = maint_val is None or maint_val <= 0
    alert_message = (
        f"Maintenance amount is missing for {shop_name} ({billing_month}). "
        "Please enter maintenance manually."
        if maintenance_missing_alert
        else None
    )

    eb_val = round(float(eb_charges or 0.0), 2)
    prev_out = round(float(previous_outstandings or 0.0), 2)
    eb_paid = round(float(eb_paid_online or 0.0), 2)
    acc_cash_paid = round(float(paid_acc_and_cash or 0.0), 2)
    gst_paid = round(float(paid_gst or 0.0), 2)

    monthly_total = round(
        gst_18_percent + rs_licensing_fee + cash_amount + (maint_val or 0.0) + eb_val,
        2,
    )
    total_balance = round(
        (monthly_total + prev_out) - (eb_paid + acc_cash_paid + gst_paid),
        2,
    )

    return {
        "monthly_sales": sales_val,
        "fixed_rs_licensing_fee": fixed_rs,
        "revenue_share_percent": rev_pct,
        "revenue_share_amount": revenue_share_amount,
        "total_days_in_month": total_days_in_month,
        "billed_days": effective_billed_days,
        "prorated_rent": prorated_rent,
        "effective_rent": rs_licensing_fee,
        "rs_licensing_fee": rs_licensing_fee,
        "gst_licensing_fee": gst_fee,
        "gst_18_percent": gst_18_percent,
        "cash_amount": cash_amount,
        "maintenance": maint_val,
        "maintenance_missing_alert": maintenance_missing_alert,
        "alert_message": alert_message,
        "eb_charges": eb_val,
        "monthly_total": monthly_total,
        "previous_outstandings": prev_out,
        "eb_paid_online": eb_paid,
        "paid_acc_and_cash": acc_cash_paid,
        "paid_gst": gst_paid,
        "total_balance": total_balance,
    }


def validate_payment_bounds(
    *,
    eb_paid_online: float,
    eb_charges: float,
    paid_acc_and_cash: float,
    monthly_total: float,
    paid_gst: float,
    gst_licensing_fee: float,
) -> None:
    """Validate that payment amounts are non-negative and do not exceed billed charges."""
    if eb_paid_online < 0 or eb_paid_online > eb_charges:
        raise ValueError(
            f"EB Paid Online (₹{eb_paid_online}) cannot exceed EB Charges (₹{eb_charges})."
        )
    if paid_acc_and_cash < 0 or paid_acc_and_cash > monthly_total:
        raise ValueError(
            f"Paid Acc & Cash (₹{paid_acc_and_cash}) cannot exceed Monthly Total (₹{monthly_total})."
        )
    if paid_gst < 0 or paid_gst > gst_licensing_fee:
        raise ValueError(
            f"Paid GST (₹{paid_gst}) cannot exceed GST (18%) (₹{gst_licensing_fee})."
        )


def _clamp_payments_to_charges(
    *,
    eb_paid_online: float,
    paid_acc_and_cash: float,
    paid_gst: float,
    eb_charges: float,
    monthly_total: float,
    gst_licensing_fee: float,
) -> tuple[float, float, float]:
    """Clamp preserved payments so regenerated bills never exceed updated charges."""
    clamped_eb = round(min(max(0.0, eb_paid_online), max(0.0, eb_charges)), 2)
    clamped_acc_cash = round(min(max(0.0, paid_acc_and_cash), max(0.0, monthly_total)), 2)
    clamped_gst = round(min(max(0.0, paid_gst), max(0.0, gst_licensing_fee)), 2)
    return clamped_eb, clamped_acc_cash, clamped_gst


MAX_BILL_REVISIONS = 30
_BILL_SNAPSHOT_KEYS = (
    "monthly_sales",
    "fixed_rs_licensing_fee",
    "revenue_share_percent",
    "revenue_share_amount",
    "total_days_in_month",
    "billed_days",
    "prorated_rent",
    "effective_rent",
    "rs_licensing_fee",
    "gst_licensing_fee",
    "gst_18_percent",
    "cash_amount",
    "maintenance",
    "maintenance_missing_alert",
    "alert_message",
    "eb_charges",
    "monthly_total",
    "previous_outstandings",
    "eb_paid_online",
    "paid_acc_and_cash",
    "paid_gst",
    "total_balance",
)


def _extract_bill_snapshot(bill_doc: dict[str, Any]) -> dict[str, Any]:
    """Build a serializable snapshot of a monthly_bills state for undo/redo history."""
    sales = float(bill_doc.get("monthly_sales", 0.0) or 0.0)
    fixed_rs = float(bill_doc.get("fixed_rs_licensing_fee", 0.0) or 0.0)
    rev_amt = float(bill_doc.get("revenue_share_amount", 0.0) or 0.0)
    rs_fee = float(bill_doc.get("rs_licensing_fee", 0.0) or 0.0)
    rent_basis = (
        "Revenue Share"
        if sales > 0 and rev_amt > fixed_rs and round(rs_fee, 2) == round(rev_amt, 2)
        else "Fixed RS"
    )
    snapshot: dict[str, Any] = {key: bill_doc.get(key) for key in _BILL_SNAPSHOT_KEYS}
    snapshot["calculated_rev_share"] = rev_amt
    snapshot["rent_basis"] = rent_basis
    snapshot["paid_acc_cash"] = float(bill_doc.get("paid_acc_and_cash", 0.0) or 0.0)
    updated_val = bill_doc.get("updated_at")
    snapshot["updated_at"] = (
        updated_val.isoformat() if hasattr(updated_val, "isoformat") else str(updated_val or utc_now().isoformat())
    )
    return snapshot


def _snapshots_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return all(a.get(key) == b.get(key) for key in _BILL_SNAPSHOT_KEYS)


def _snapshot_to_bill_fields(snapshot: dict[str, Any]) -> dict[str, Any]:
    fields = {key: snapshot.get(key) for key in _BILL_SNAPSHOT_KEYS}
    if fields.get("paid_acc_and_cash") is None and "paid_acc_cash" in snapshot:
        fields["paid_acc_and_cash"] = snapshot["paid_acc_cash"]
    fields["updated_at"] = utc_now()
    return fields


def _flags_from_revision(rev: Optional[dict[str, Any]]) -> dict[str, Any]:
    if rev is None or not rev.get("snapshots"):
        return {
            "can_undo": False,
            "can_redo": False,
            "current_step": 1,
            "total_steps": 1,
        }
    total = len(rev["snapshots"])
    idx = min(max(0, int(rev.get("current_index", 0))), total - 1)
    return {
        "can_undo": idx > 0,
        "can_redo": idx < total - 1,
        "current_step": idx + 1,
        "total_steps": total,
    }


def _attach_revision_flags(
    db: Database,
    serialized_bill: dict[str, Any],
    revision_doc: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    if revision_doc is None:
        revision_doc = db[BILL_REVISIONS_COLLECTION].find_one(
            {
                "shop_id": serialized_bill["shop_id"],
                "billing_month": serialized_bill["billing_month"],
            }
        )
    serialized_bill.update(_flags_from_revision(revision_doc))
    return serialized_bill


def _attach_revision_flags_bulk(
    db: Database,
    serialized_bills: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not serialized_bills:
        return serialized_bills
    rev_map = {
        (rev.get("shop_id"), rev.get("billing_month")): rev
        for rev in db[BILL_REVISIONS_COLLECTION].find()
    }
    for bill in serialized_bills:
        rev = rev_map.get((bill.get("shop_id"), bill.get("billing_month")))
        bill.update(_flags_from_revision(rev))
    return serialized_bills


def record_bill_revision(
    db: Database,
    bill_doc: dict[str, Any],
    *,
    seed_if_missing: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Record an ordered snapshot into bill_revisions for (shop_id, billing_month),
    clearing forward redo steps on new edits and capping history at 30 snapshots.
    """
    ensure_bill_revision_indexes(db)
    shop_id = bill_doc["shop_id"]
    billing_month = bill_doc["billing_month"]
    bill_id = str(bill_doc.get("_id") or bill_doc.get("id") or "")
    new_snap = _extract_bill_snapshot(bill_doc)
    now = utc_now()

    rev = db[BILL_REVISIONS_COLLECTION].find_one(
        {"shop_id": shop_id, "billing_month": billing_month}
    )

    if rev is None:
        snapshots: list[dict[str, Any]] = []
        if seed_if_missing is not None:
            seed_snap = _extract_bill_snapshot(seed_if_missing)
            snapshots.append(seed_snap)
            if not _snapshots_equal(seed_snap, new_snap):
                snapshots.append(new_snap)
        else:
            snapshots.append(new_snap)
        current_index = len(snapshots) - 1
        db[BILL_REVISIONS_COLLECTION].insert_one(
            {
                "shop_id": shop_id,
                "billing_month": billing_month,
                "bill_id": bill_id,
                "snapshots": snapshots,
                "current_index": current_index,
                "updated_at": now,
            }
        )
        return {
            "can_undo": current_index > 0,
            "can_redo": False,
            "current_step": current_index + 1,
            "total_steps": len(snapshots),
        }

    snapshots = list(rev.get("snapshots", []))
    if not snapshots:
        if seed_if_missing is not None:
            seed_snap = _extract_bill_snapshot(seed_if_missing)
            snapshots = [seed_snap]
            if not _snapshots_equal(seed_snap, new_snap):
                snapshots.append(new_snap)
        else:
            snapshots = [new_snap]
        current_index = len(snapshots) - 1
    else:
        current_index = min(
            max(0, int(rev.get("current_index", len(snapshots) - 1))),
            len(snapshots) - 1,
        )
        if _snapshots_equal(snapshots[current_index], new_snap):
            return _flags_from_revision(rev)
        snapshots = snapshots[: current_index + 1]
        snapshots.append(new_snap)
        if len(snapshots) > MAX_BILL_REVISIONS:
            snapshots = snapshots[-MAX_BILL_REVISIONS:]
        current_index = len(snapshots) - 1

    db[BILL_REVISIONS_COLLECTION].update_one(
        {"_id": rev["_id"]},
        {
            "$set": {
                "bill_id": bill_id or rev.get("bill_id", ""),
                "snapshots": snapshots,
                "current_index": current_index,
                "updated_at": now,
            }
        },
    )
    return {
        "can_undo": current_index > 0,
        "can_redo": False,
        "current_step": current_index + 1,
        "total_steps": len(snapshots),
    }


def _get_prior_outstanding_balance(
    db: Database,
    shop_id: str,
    target_month: str,
) -> float:
    prior_bills = list(
        db[MONTHLY_BILLS_COLLECTION]
        .find({"shop_id": shop_id, "billing_month": {"$lt": target_month}})
        .sort("billing_month", -1)
    )
    if not prior_bills:
        return 0.0
    return round(max(0.0, float(prior_bills[0].get("total_balance", 0.0))), 2)


def _lookup_shop_sales(
    sales_by_shop: dict[str, float],
    shop: dict[str, Any],
) -> Optional[float]:
    if not sales_by_shop:
        return None
    if shop["id"] in sales_by_shop:
        return float(sales_by_shop[shop["id"]])
    if shop["shop_name"] in sales_by_shop:
        return float(sales_by_shop[shop["shop_name"]])
    target_norm = normalize_shop_name(shop["shop_name"])
    for key, val in sales_by_shop.items():
        if normalize_shop_name(key) == target_norm:
            return float(val)
    return None


def generate_bills(
    db: Database,
    billing_month: Optional[str] = None,
    shop_id: Optional[str] = None,
    sales_by_shop: Optional[dict[str, float]] = None,
    background_tasks: Optional[BackgroundTasks] = None,
    actor_role: Optional[str] = None,
    skip_existing: bool = False,
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """
    Generate or refresh monthly bills for a specific shop or all Active shops,
    auto-carrying forward previous outstandings and collecting maintenance alerts.
    """
    ensure_bill_indexes(db)
    cleaned_month = clean_optional_billing_month(billing_month)
    if cleaned_month is None:
        normalized_month = date.today().strftime("%Y-%m")
    else:
        normalized_month = normalize_billing_month(cleaned_month)
    if not normalized_month:
        raise ValidationError(f"Invalid billing_month '{billing_month}'. Use YYYY-MM format.")

    if shop_id is not None:
        target_shops = [get_shop_by_id(db, shop_id)]
    else:
        target_shops = list_shops(db, status="Active")

    sales_map = sales_by_shop or {}
    generated: list[dict[str, Any]] = []
    alerts: list[str] = []
    now = utc_now()

    for shop in target_shops:
        sid = shop["id"]
        existing = db[MONTHLY_BILLS_COLLECTION].find_one(
            {"shop_id": sid, "billing_month": normalized_month}
        )
        if skip_existing and existing is not None:
            continue
        eb_doc = db[EB_READINGS_COLLECTION].find_one(
            {"shop_id": sid, "billing_month": normalized_month}
        )
        agreement_start = (
            normalize_billing_month(shop.get("agreement_date"))
            if shop.get("agreement_date")
            else None
        )
        is_pre_agreement = (
            agreement_start is not None and normalized_month < agreement_start
        )

        provided_sales = _lookup_shop_sales(sales_map, shop)
        if provided_sales is not None:
            monthly_sales = provided_sales
        elif existing is not None:
            monthly_sales = float(existing.get("monthly_sales", 0.0))
        else:
            monthly_sales = 0.0

        if is_pre_agreement:
            eb_charges = 0.0
        else:
            eb_charges = (
                float(eb_doc["total_eb_charges"])
                if eb_doc is not None
                else (float(existing.get("eb_charges", 0.0)) if existing else 0.0)
            )

        gst_fee = (
            float(existing["gst_licensing_fee"])
            if existing is not None and "gst_licensing_fee" in existing
            else float(shop.get("default_gst_licensing_fee", 0.0))
        )
        maintenance = (
            existing.get("maintenance")
            if existing is not None and "maintenance" in existing
            else shop.get("default_maintenance")
        )
        previous_outstandings = (
            float(existing["previous_outstandings"])
            if existing is not None and "previous_outstandings" in existing
            else _get_prior_outstanding_balance(db, sid, normalized_month)
        )

        prelim = calculate_monthly_bill_fields(
            shop_name=shop["shop_name"],
            billing_month=normalized_month,
            monthly_sales=monthly_sales,
            fixed_rs_licensing_fee=float(shop.get("fixed_rs_licensing_fee", 0.0)),
            revenue_share_percent=float(shop.get("revenue_share_percent", 0.0)),
            gst_licensing_fee=gst_fee,
            maintenance=maintenance,
            eb_charges=eb_charges,
            previous_outstandings=previous_outstandings,
        )
        clamped_eb, clamped_acc_cash, clamped_gst = _clamp_payments_to_charges(
            eb_paid_online=float(existing.get("eb_paid_online", 0.0)) if existing else 0.0,
            paid_acc_and_cash=float(existing.get("paid_acc_and_cash", 0.0)) if existing else 0.0,
            paid_gst=float(existing.get("paid_gst", 0.0)) if existing else 0.0,
            eb_charges=prelim["eb_charges"],
            monthly_total=prelim["monthly_total"],
            gst_licensing_fee=prelim["gst_licensing_fee"],
        )
        calculated = calculate_monthly_bill_fields(
            shop_name=shop["shop_name"],
            billing_month=normalized_month,
            monthly_sales=monthly_sales,
            fixed_rs_licensing_fee=float(shop.get("fixed_rs_licensing_fee", 0.0)),
            revenue_share_percent=float(shop.get("revenue_share_percent", 0.0)),
            gst_licensing_fee=gst_fee,
            maintenance=maintenance,
            eb_charges=eb_charges,
            previous_outstandings=previous_outstandings,
            eb_paid_online=clamped_eb,
            paid_acc_and_cash=clamped_acc_cash,
            paid_gst=clamped_gst,
        )

        bill_fields = {
            "sno": shop.get("sno"),
            "shop_id": sid,
            "shop_name": shop["shop_name"],
            "shop_numbers": shop.get("shop_numbers", []),
            "billing_month": normalized_month,
            **calculated,
            "updated_at": now,
        }

        if existing is not None:
            db[MONTHLY_BILLS_COLLECTION].update_one(
                {"_id": existing["_id"]},
                {"$set": bill_fields},
            )
            saved = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": existing["_id"]})
        else:
            bill_fields["created_at"] = now
            res = db[MONTHLY_BILLS_COLLECTION].insert_one(bill_fields)
            saved = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": res.inserted_id})

        assert saved is not None
        check_and_notify_advance_threshold(db, shop, saved, background_tasks=background_tasks)
        flags = record_bill_revision(db, saved)
        serialized = serialize_bill(saved)
        serialized.update(flags)
        _apply_advance_alert_fields(serialized, shop, actor_role=actor_role)
        generated.append(serialized)
        if serialized["maintenance_missing_alert"] and serialized["alert_message"]:
            alerts.append(serialized["alert_message"])

    return normalized_month, generated, alerts


def sync_eb_charges_for_month(
    db: Database,
    shop_id: str,
    billing_month: str,
    total_eb_charges: float,
    background_tasks: Optional[BackgroundTasks] = None,
) -> Optional[dict[str, Any]]:
    """Update eb_charges in monthly_bills for (shop_id, billing_month) and recompute totals."""
    existing = db[MONTHLY_BILLS_COLLECTION].find_one(
        {"shop_id": shop_id, "billing_month": billing_month}
    )
    if existing is None:
        return None

    prelim = calculate_monthly_bill_fields(
        shop_name=existing["shop_name"],
        billing_month=billing_month,
        monthly_sales=float(existing.get("monthly_sales", 0.0)),
        fixed_rs_licensing_fee=float(existing.get("fixed_rs_licensing_fee", 0.0)),
        revenue_share_percent=float(existing.get("revenue_share_percent", 0.0)),
        gst_licensing_fee=float(existing.get("gst_licensing_fee", 0.0)),
        maintenance=existing.get("maintenance"),
        eb_charges=total_eb_charges,
        previous_outstandings=float(existing.get("previous_outstandings", 0.0)),
        rs_licensing_fee_override=float(existing.get("rs_licensing_fee", 0.0)),
    )
    clamped_eb, clamped_acc_cash, clamped_gst = _clamp_payments_to_charges(
        eb_paid_online=float(existing.get("eb_paid_online", 0.0)),
        paid_acc_and_cash=float(existing.get("paid_acc_and_cash", 0.0)),
        paid_gst=float(existing.get("paid_gst", 0.0)),
        eb_charges=prelim["eb_charges"],
        monthly_total=prelim["monthly_total"],
        gst_licensing_fee=prelim["gst_licensing_fee"],
    )
    calculated = calculate_monthly_bill_fields(
        shop_name=existing["shop_name"],
        billing_month=billing_month,
        monthly_sales=float(existing.get("monthly_sales", 0.0)),
        fixed_rs_licensing_fee=float(existing.get("fixed_rs_licensing_fee", 0.0)),
        revenue_share_percent=float(existing.get("revenue_share_percent", 0.0)),
        gst_licensing_fee=float(existing.get("gst_licensing_fee", 0.0)),
        maintenance=existing.get("maintenance"),
        eb_charges=total_eb_charges,
        previous_outstandings=float(existing.get("previous_outstandings", 0.0)),
        eb_paid_online=clamped_eb,
        paid_acc_and_cash=clamped_acc_cash,
        paid_gst=clamped_gst,
        rs_licensing_fee_override=float(existing.get("rs_licensing_fee", 0.0)),
    )
    calculated["updated_at"] = utc_now()
    db[MONTHLY_BILLS_COLLECTION].update_one(
        {"_id": existing["_id"]},
        {"$set": calculated},
    )
    updated = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": existing["_id"]})
    assert updated is not None
    try:
        shop_doc = get_shop_by_id(db, shop_id)
    except Exception:
        shop_doc = None
    check_and_notify_advance_threshold(db, shop_doc, updated, background_tasks=background_tasks)
    flags = record_bill_revision(db, updated, seed_if_missing=existing)
    serialized = serialize_bill(updated)
    serialized.update(flags)
    return serialized


def _cleanup_orphan_records_and_get_valid_shop_ids(db: Database) -> set[str]:
    """
    Fetch valid shop_ids from shops collection and purge any stale orphaned
    monthly_bills, bill_revisions, and eb_readings whose shop no longer exists.
    """
    valid_ids = {str(doc["_id"]) for doc in db[SHOPS_COLLECTION].find() if doc.get("_id") is not None}
    valid_list = list(valid_ids)
    orphan_query: dict[str, Any] = {"shop_id": {"$nin": valid_list}} if valid_list else {}
    db[MONTHLY_BILLS_COLLECTION].delete_many(orphan_query)
    db[BILL_REVISIONS_COLLECTION].delete_many(orphan_query)
    db[EB_READINGS_COLLECTION].delete_many(orphan_query)
    return valid_ids


_STRICT_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_STRICT_YEAR_RE = re.compile(r"^\d{4}$")


def get_bills_report(
    db: Database,
    *,
    mode: str,
    month: Optional[str] = None,
    year: Optional[str] = None,
    start_month: Optional[str] = None,
    end_month: Optional[str] = None,
) -> dict[str, Any]:
    """
    Aggregate monthly_bills and eb_readings for monthly, yearly, or inclusive month-range
    overview reports with strict input validation.
    """
    cleaned_mode = (mode or "").strip().lower()
    if cleaned_mode == "monthly":
        month_str = (month or "").strip()
        if not _STRICT_MONTH_RE.fullmatch(month_str):
            raise ValueError(
                "Invalid month format. Expected YYYY-MM (e.g., 2026-01)."
            )
        query: dict[str, Any] = {"billing_month": month_str}
        period_label = month_str
    elif cleaned_mode == "yearly":
        year_str = (year or "").strip()
        if not _STRICT_YEAR_RE.fullmatch(year_str) or not (2000 <= int(year_str) <= 2100):
            raise ValueError(
                "Invalid year format. Expected 4-digit year (e.g., 2026)."
            )
        query = {"billing_month": {"$regex": f"^{year_str}-"}}
        period_label = year_str
    elif cleaned_mode == "range":
        start_str = (start_month or "").strip()
        end_str = (end_month or "").strip()
        if not _STRICT_MONTH_RE.fullmatch(start_str) or not _STRICT_MONTH_RE.fullmatch(end_str):
            raise ValueError(
                "Invalid month format. Expected YYYY-MM (e.g., 2026-01)."
            )
        if start_str > end_str:
            raise ValueError("Start month cannot be later than end month.")
        query = {"billing_month": {"$gte": start_str, "$lte": end_str}}
        period_label = f"{start_str} to {end_str}"
    else:
        raise ValueError("Invalid report mode. Expected 'monthly', 'yearly', or 'range'.")

    valid_shop_ids = _cleanup_orphan_records_and_get_valid_shop_ids(db)
    bills = [
        serialize_bill(doc)
        for doc in db[MONTHLY_BILLS_COLLECTION]
        .find(query)
        .sort([("billing_month", ASCENDING), ("sno", ASCENDING), ("shop_name", ASCENDING)])
        if doc.get("shop_id") in valid_shop_ids
    ]
    eb_units_map = {
        (doc.get("shop_id"), doc.get("billing_month")): float(doc.get("total_units", 0.0))
        for doc in db[EB_READINGS_COLLECTION].find(query)
    }

    rows: list[dict[str, Any]] = []
    total_sales = 0.0
    total_rs_fee = 0.0
    total_gst = 0.0
    total_gst_licensing_fee = 0.0
    total_maintenance = 0.0
    total_eb_charges = 0.0
    total_billed = 0.0
    total_paid = 0.0
    total_pending_balance = 0.0

    for bill in bills:
        paid_sum = round(
            float(bill.get("eb_paid_online", 0.0))
            + float(bill.get("paid_acc_and_cash", 0.0))
            + float(bill.get("paid_gst", 0.0)),
            2,
        )
        maint_val = float(bill["maintenance"]) if bill.get("maintenance") is not None else 0.0
        eb_units = round(
            eb_units_map.get((bill.get("shop_id"), bill.get("billing_month")), 0.0),
            2,
        )

        total_sales += float(bill.get("monthly_sales", 0.0))
        total_rs_fee += float(bill.get("rs_licensing_fee", 0.0))
        total_gst += float(bill.get("gst_18_percent", 0.0))
        total_gst_licensing_fee += float(bill.get("gst_licensing_fee", 0.0))
        total_maintenance += maint_val
        total_eb_charges += float(bill.get("eb_charges", 0.0))
        total_billed += float(bill.get("monthly_total", 0.0))
        total_paid += paid_sum
        total_pending_balance += float(bill.get("total_balance", 0.0))

        rows.append(
            {
                "id": bill["id"],
                "sno": bill.get("sno"),
                "shop_id": bill["shop_id"],
                "shop_name": bill["shop_name"],
                "shop_numbers": bill.get("shop_numbers", []),
                "billing_month": bill["billing_month"],
                "monthly_sales": round(float(bill.get("monthly_sales", 0.0)), 2),
                "rs_licensing_fee": round(float(bill.get("rs_licensing_fee", 0.0)), 2),
                "gst_licensing_fee": round(float(bill.get("gst_licensing_fee", 0.0)), 2),
                "gst_18_percent": round(float(bill.get("gst_18_percent", 0.0)), 2),
                "cash_amount": round(float(bill.get("cash_amount", 0.0)), 2),
                "maintenance": bill.get("maintenance"),
                "maintenance_missing_alert": bool(bill.get("maintenance_missing_alert", False)),
                "eb_units": eb_units,
                "eb_charges": round(float(bill.get("eb_charges", 0.0)), 2),
                "monthly_total": round(float(bill.get("monthly_total", 0.0)), 2),
                "previous_outstandings": round(float(bill.get("previous_outstandings", 0.0)), 2),
                "total_paid": paid_sum,
                "total_balance": round(float(bill.get("total_balance", 0.0)), 2),
            }
        )

    return {
        "mode": cleaned_mode,
        "period_label": period_label,
        "has_data": len(rows) > 0,
        "bill_count": len(rows),
        "total_sales": round(total_sales, 2),
        "total_rs_fee": round(total_rs_fee, 2),
        "total_gst": round(total_gst, 2),
        "total_gst_licensing_fee": round(total_gst_licensing_fee, 2),
        "total_maintenance": round(total_maintenance, 2),
        "total_eb_charges": round(total_eb_charges, 2),
        "total_billed": round(total_billed, 2),
        "total_paid": round(total_paid, 2),
        "total_pending_balance": round(total_pending_balance, 2),
        "rows": rows,
    }


def list_bills(
    db: Database,
    billing_month: Optional[str] = None,
    shop_id: Optional[str] = None,
    actor_role: Optional[str] = None,
) -> list[dict[str, Any]]:
    """List monthly bills filtered optionally by billing_month and/or shop_id."""
    valid_shop_ids = _cleanup_orphan_records_and_get_valid_shop_ids(db)
    query: dict[str, Any] = {}
    if billing_month:
        normalized = normalize_billing_month(billing_month)
        if not normalized:
            raise ValidationError(f"Invalid billing_month '{billing_month}'. Use YYYY-MM format.")
        query["billing_month"] = normalized
    if shop_id:
        query["shop_id"] = shop_id

    shops_by_id = {s["id"]: s for s in list_shops(db)} if actor_role in ADVANCE_ALERT_ROLES else {}
    cursor = db[MONTHLY_BILLS_COLLECTION].find(query).sort(
        [("billing_month", ASCENDING), ("sno", ASCENDING), ("shop_name", ASCENDING)]
    )
    bills = _attach_revision_flags_bulk(
        db,
        [serialize_bill(doc) for doc in cursor if doc.get("shop_id") in valid_shop_ids],
    )
    for b in bills:
        _apply_advance_alert_fields(b, shops_by_id.get(b.get("shop_id", "")), actor_role=actor_role)
    return bills


def get_bill_by_id(
    db: Database,
    bill_id: str,
    actor_role: Optional[str] = None,
) -> dict[str, Any]:
    """Fetch a single monthly bill by ObjectId string."""
    try:
        oid = parse_object_id(bill_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    doc = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": oid})
    if doc is None:
        raise ResourceNotFoundError(f"Bill '{bill_id}' not found.")
    serialized = _attach_revision_flags(db, serialize_bill(doc))
    shop_doc = None
    if actor_role in ADVANCE_ALERT_ROLES and doc.get("shop_id"):
        try:
            shop_doc = get_shop_by_id(db, doc["shop_id"])
        except Exception:
            shop_doc = None
    return _apply_advance_alert_fields(serialized, shop_doc, actor_role=actor_role)


def update_bill(
    db: Database,
    bill_id: str,
    payload: BillUpdateRequest,
    background_tasks: Optional[BackgroundTasks] = None,
    actor_role: Optional[str] = None,
) -> dict[str, Any]:
    """Manually edit bill sales, charges, or payments and recompute all formulas."""
    try:
        oid = parse_object_id(bill_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    existing = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": oid})
    if existing is None:
        raise ResourceNotFoundError(f"Bill '{bill_id}' not found.")

    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        return _attach_revision_flags(db, serialize_bill(existing))

    # Determine whether RS fee should be recomputed from sales/billed_days or overridden/preserved
    rs_override: Optional[float]
    if "rs_licensing_fee" in updates and updates["rs_licensing_fee"] is not None:
        rs_override = float(updates["rs_licensing_fee"])
    elif (
        ("monthly_sales" in updates and updates["monthly_sales"] is not None)
        or ("billed_days" in updates and updates["billed_days"] is not None)
    ):
        rs_override = None
    else:
        rs_override = float(existing.get("rs_licensing_fee", 0.0))

    # Refresh fixed RS / revenue share percent from shop if present in DB
    fixed_rs = float(existing.get("fixed_rs_licensing_fee", 0.0))
    rev_pct = float(existing.get("revenue_share_percent", 0.0))
    shop_doc: Optional[dict[str, Any]] = None
    if existing.get("shop_id"):
        try:
            shop_doc = get_shop_by_id(db, existing["shop_id"])
            fixed_rs = float(shop_doc.get("fixed_rs_licensing_fee", fixed_rs))
            rev_pct = float(shop_doc.get("revenue_share_percent", rev_pct))
        except Exception:
            shop_doc = None

    calculated = calculate_monthly_bill_fields(
        shop_name=existing["shop_name"],
        billing_month=existing["billing_month"],
        monthly_sales=updates.get("monthly_sales", existing.get("monthly_sales", 0.0)),
        fixed_rs_licensing_fee=fixed_rs,
        revenue_share_percent=rev_pct,
        gst_licensing_fee=updates.get(
            "gst_licensing_fee", existing.get("gst_licensing_fee", 0.0)
        ),
        maintenance=(
            updates["maintenance"]
            if "maintenance" in updates
            else existing.get("maintenance")
        ),
        eb_charges=updates.get("eb_charges", existing.get("eb_charges", 0.0)),
        previous_outstandings=updates.get(
            "previous_outstandings", existing.get("previous_outstandings", 0.0)
        ),
        eb_paid_online=updates.get("eb_paid_online", existing.get("eb_paid_online", 0.0)),
        paid_acc_and_cash=updates.get(
            "paid_acc_and_cash", existing.get("paid_acc_and_cash", 0.0)
        ),
        paid_gst=updates.get("paid_gst", existing.get("paid_gst", 0.0)),
        rs_licensing_fee_override=rs_override,
        billed_days=updates.get("billed_days", existing.get("billed_days")),
    )
    validate_payment_bounds(
        eb_paid_online=calculated["eb_paid_online"],
        eb_charges=calculated["eb_charges"],
        paid_acc_and_cash=calculated["paid_acc_and_cash"],
        monthly_total=calculated["monthly_total"],
        paid_gst=calculated["paid_gst"],
        gst_licensing_fee=calculated["gst_licensing_fee"],
    )
    calculated["updated_at"] = utc_now()

    db[MONTHLY_BILLS_COLLECTION].update_one({"_id": oid}, {"$set": calculated})
    updated = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": oid})
    assert updated is not None
    check_and_notify_advance_threshold(db, shop_doc, updated, background_tasks=background_tasks)
    flags = record_bill_revision(db, updated, seed_if_missing=existing)
    serialized = serialize_bill(updated)
    serialized.update(flags)
    return _apply_advance_alert_fields(serialized, shop_doc, actor_role=actor_role)


def get_bill_history(db: Database, bill_id: str) -> dict[str, Any]:
    """Return persistent undo/redo availability and step count for a bill."""
    try:
        oid = parse_object_id(bill_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    doc = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": oid})
    if doc is None:
        raise ResourceNotFoundError(f"Bill '{bill_id}' not found.")

    rev = db[BILL_REVISIONS_COLLECTION].find_one(
        {"shop_id": doc["shop_id"], "billing_month": doc["billing_month"]}
    )
    return _flags_from_revision(rev)


def _step_bill_revision(
    db: Database,
    bill_id: str,
    direction: int,
) -> dict[str, Any]:
    try:
        oid = parse_object_id(bill_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    doc = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": oid})
    if doc is None:
        raise ResourceNotFoundError(f"Bill '{bill_id}' not found.")

    rev = db[BILL_REVISIONS_COLLECTION].find_one(
        {"shop_id": doc["shop_id"], "billing_month": doc["billing_month"]}
    )
    snapshots = list(rev.get("snapshots", [])) if rev else []
    current_index = int(rev.get("current_index", 0)) if rev else 0

    if direction < 0:
        if not snapshots or current_index <= 0:
            raise ValueError("Nothing to undo for this shop.")
        new_index = current_index - 1
    else:
        if not snapshots or current_index >= len(snapshots) - 1:
            raise ValueError("Nothing to redo for this shop.")
        new_index = current_index + 1

    restored_fields = _snapshot_to_bill_fields(snapshots[new_index])
    db[MONTHLY_BILLS_COLLECTION].update_one({"_id": oid}, {"$set": restored_fields})
    assert rev is not None
    db[BILL_REVISIONS_COLLECTION].update_one(
        {"_id": rev["_id"]},
        {"$set": {"current_index": new_index, "updated_at": utc_now()}},
    )

    updated_doc = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": oid})
    assert updated_doc is not None
    serialized = serialize_bill(updated_doc)
    serialized.update(
        {
            "can_undo": new_index > 0,
            "can_redo": new_index < len(snapshots) - 1,
            "current_step": new_index + 1,
            "total_steps": len(snapshots),
        }
    )
    return serialized


def undo_bill_revision(db: Database, bill_id: str) -> dict[str, Any]:
    """Revert a bill to the previous MongoDB-persisted snapshot."""
    return _step_bill_revision(db, bill_id, direction=-1)


def redo_bill_revision(db: Database, bill_id: str) -> dict[str, Any]:
    """Advance a bill to the next MongoDB-persisted redo snapshot."""
    return _step_bill_revision(db, bill_id, direction=1)


def _cleanup_orphan_records_and_get_valid_shop_ids(db: Database) -> set[str]:
    """
    Fetch valid shop_ids from shops collection and purge any stale orphaned
    monthly_bills, bill_revisions, and eb_readings whose shop no longer exists.
    """
    valid_ids = {str(doc["_id"]) for doc in db[SHOPS_COLLECTION].find() if doc.get("_id") is not None}
    valid_list = list(valid_ids)
    orphan_query: dict[str, Any] = {"shop_id": {"$nin": valid_list}} if valid_list else {}
    db[MONTHLY_BILLS_COLLECTION].delete_many(orphan_query)
    db[BILL_REVISIONS_COLLECTION].delete_many(orphan_query)
    db[EB_READINGS_COLLECTION].delete_many(orphan_query)
    return valid_ids


_STRICT_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_STRICT_YEAR_RE = re.compile(r"^\d{4}$")


def get_bills_report(
    db: Database,
    *,
    mode: str,
    month: Optional[str] = None,
    year: Optional[str] = None,
    start_month: Optional[str] = None,
    end_month: Optional[str] = None,
) -> dict[str, Any]:
    """
    Aggregate monthly_bills and eb_readings for monthly, yearly, or inclusive month-range
    overview reports with strict input validation.
    """
    cleaned_mode = (mode or "").strip().lower()
    if cleaned_mode == "monthly":
        month_str = (month or "").strip()
        if not _STRICT_MONTH_RE.fullmatch(month_str):
            raise ValueError(
                "Invalid month format. Expected YYYY-MM (e.g., 2026-01)."
            )
        query: dict[str, Any] = {"billing_month": month_str}
        period_label = month_str
    elif cleaned_mode == "yearly":
        year_str = (year or "").strip()
        if not _STRICT_YEAR_RE.fullmatch(year_str) or not (2000 <= int(year_str) <= 2100):
            raise ValueError(
                "Invalid year format. Expected 4-digit year (e.g., 2026)."
            )
        query = {"billing_month": {"$regex": f"^{year_str}-"}}
        period_label = year_str
    elif cleaned_mode == "range":
        start_str = (start_month or "").strip()
        end_str = (end_month or "").strip()
        if not _STRICT_MONTH_RE.fullmatch(start_str) or not _STRICT_MONTH_RE.fullmatch(end_str):
            raise ValueError(
                "Invalid month format. Expected YYYY-MM (e.g., 2026-01)."
            )
        if start_str > end_str:
            raise ValueError("Start month cannot be later than end month.")
        query = {"billing_month": {"$gte": start_str, "$lte": end_str}}
        period_label = f"{start_str} to {end_str}"
    else:
        raise ValueError("Invalid report mode. Expected 'monthly', 'yearly', or 'range'.")

    valid_shop_ids = _cleanup_orphan_records_and_get_valid_shop_ids(db)
    bills = [
        serialize_bill(doc)
        for doc in db[MONTHLY_BILLS_COLLECTION]
        .find(query)
        .sort([("billing_month", ASCENDING), ("sno", ASCENDING), ("shop_name", ASCENDING)])
        if doc.get("shop_id") in valid_shop_ids
    ]
    eb_units_map = {
        (doc.get("shop_id"), doc.get("billing_month")): float(doc.get("total_units", 0.0))
        for doc in db[EB_READINGS_COLLECTION].find(query)
    }

    rows: list[dict[str, Any]] = []
    total_sales = 0.0
    total_rs_fee = 0.0
    total_gst = 0.0
    total_gst_licensing_fee = 0.0
    total_maintenance = 0.0
    total_eb_charges = 0.0
    total_billed = 0.0
    total_paid = 0.0
    total_pending_balance = 0.0

    for bill in bills:
        paid_sum = round(
            float(bill.get("eb_paid_online", 0.0))
            + float(bill.get("paid_acc_and_cash", 0.0))
            + float(bill.get("paid_gst", 0.0)),
            2,
        )
        maint_val = float(bill["maintenance"]) if bill.get("maintenance") is not None else 0.0
        eb_units = round(
            eb_units_map.get((bill.get("shop_id"), bill.get("billing_month")), 0.0),
            2,
        )

        total_sales += float(bill.get("monthly_sales", 0.0))
        total_rs_fee += float(bill.get("rs_licensing_fee", 0.0))
        total_gst += float(bill.get("gst_18_percent", 0.0))
        total_gst_licensing_fee += float(bill.get("gst_licensing_fee", 0.0))
        total_maintenance += maint_val
        total_eb_charges += float(bill.get("eb_charges", 0.0))
        total_billed += float(bill.get("monthly_total", 0.0))
        total_paid += paid_sum
        total_pending_balance += float(bill.get("total_balance", 0.0))

        rows.append(
            {
                "id": bill["id"],
                "sno": bill.get("sno"),
                "shop_id": bill["shop_id"],
                "shop_name": bill["shop_name"],
                "shop_numbers": bill.get("shop_numbers", []),
                "billing_month": bill["billing_month"],
                "monthly_sales": round(float(bill.get("monthly_sales", 0.0)), 2),
                "rs_licensing_fee": round(float(bill.get("rs_licensing_fee", 0.0)), 2),
                "gst_licensing_fee": round(float(bill.get("gst_licensing_fee", 0.0)), 2),
                "gst_18_percent": round(float(bill.get("gst_18_percent", 0.0)), 2),
                "cash_amount": round(float(bill.get("cash_amount", 0.0)), 2),
                "maintenance": bill.get("maintenance"),
                "maintenance_missing_alert": bool(bill.get("maintenance_missing_alert", False)),
                "eb_units": eb_units,
                "eb_charges": round(float(bill.get("eb_charges", 0.0)), 2),
                "monthly_total": round(float(bill.get("monthly_total", 0.0)), 2),
                "previous_outstandings": round(float(bill.get("previous_outstandings", 0.0)), 2),
                "total_paid": paid_sum,
                "total_balance": round(float(bill.get("total_balance", 0.0)), 2),
            }
        )

    return {
        "mode": cleaned_mode,
        "period_label": period_label,
        "has_data": len(rows) > 0,
        "bill_count": len(rows),
        "total_sales": round(total_sales, 2),
        "total_rs_fee": round(total_rs_fee, 2),
        "total_gst": round(total_gst, 2),
        "total_gst_licensing_fee": round(total_gst_licensing_fee, 2),
        "total_maintenance": round(total_maintenance, 2),
        "total_eb_charges": round(total_eb_charges, 2),
        "total_billed": round(total_billed, 2),
        "total_paid": round(total_paid, 2),
        "total_pending_balance": round(total_pending_balance, 2),
        "rows": rows,
    }

