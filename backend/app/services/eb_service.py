from datetime import date
from typing import Any, Optional

from pymongo import ASCENDING
from pymongo.database import Database

from ..models.eb_model import (
    DEFAULT_UNIT_RATE,
    EB_READINGS_COLLECTION,
    build_eb_document,
    compute_meter_entry,
    ensure_eb_indexes,
    generate_sub_meter_id,
    serialize_eb_reading,
    summarize_eb_meters,
)
from ..schemas.eb_schema import EBReadingUpsert, SubMeterCreate, SubMeterUpdate
from ..utils.date_helpers import utc_now
from ..utils.parsers import clean_optional_billing_month, normalize_billing_month
from .billing_service import sync_eb_charges_for_month
from .exceptions import ResourceNotFoundError, ValidationError
from .shop_service import get_shop_by_id, list_shops


def _require_valid_month(billing_month: Optional[str]) -> str:
    cleaned = clean_optional_billing_month(billing_month)
    if cleaned is None:
        return date.today().strftime("%Y-%m")
    normalized = normalize_billing_month(cleaned)
    if not normalized:
        raise ValidationError(f"Invalid billing_month '{billing_month}'. Use YYYY-MM format.")
    return normalized


def _get_agreement_start_month(shop: dict[str, Any]) -> Optional[str]:
    agreement_date = shop.get("agreement_date")
    if not agreement_date:
        return None
    return normalize_billing_month(agreement_date)


def _is_before_agreement(
    billing_month: str,
    agreement_start_month: Optional[str],
) -> bool:
    return agreement_start_month is not None and billing_month < agreement_start_month


def _get_previous_month_str(billing_month: str) -> str:
    """Return the immediately preceding YYYY-MM string (e.g. '2026-06' -> '2026-05')."""
    year_str, month_str = billing_month.split("-")
    year = int(year_str)
    month = int(month_str)
    if month == 1:
        return f"{year - 1:04d}-12"
    return f"{year:04d}-{month - 1:02d}"


def _attach_agreement_meta(
    record: dict[str, Any],
    agreement_start_month: Optional[str],
) -> dict[str, Any]:
    billing_month = record.get("billing_month", "")
    pre_agreement = _is_before_agreement(billing_month, agreement_start_month)
    record["agreement_start_month"] = agreement_start_month
    record["eb_active"] = not pre_agreement
    if pre_agreement and agreement_start_month:
        record["note"] = f"Agreement starts from {agreement_start_month}"
        record["meters"] = []
        record["total_units"] = 0.0
        record["total_eb_charges"] = 0.0
    else:
        record.setdefault("note", None)
    return record


def _build_pre_agreement_record(
    shop: dict[str, Any],
    billing_month: str,
    agreement_start_month: str,
) -> dict[str, Any]:
    return {
        "id": "",
        "shop_id": shop["id"],
        "shop_name": shop["shop_name"],
        "billing_month": billing_month,
        "agreement_start_month": agreement_start_month,
        "eb_active": False,
        "note": f"Agreement starts from {agreement_start_month}",
        "reading_date": None,
        "meters": [],
        "total_units": 0.0,
        "unit_rate": DEFAULT_UNIT_RATE,
        "total_eb_charges": 0.0,
        "created_at": None,
        "updated_at": None,
    }


def _find_valid_previous_doc(
    db: Database,
    shop_id: str,
    billing_month: str,
    agreement_start_month: Optional[str],
) -> Optional[dict[str, Any]]:
    prev_month = _get_previous_month_str(billing_month)
    if _is_before_agreement(prev_month, agreement_start_month):
        return None
    return db[EB_READINGS_COLLECTION].find_one(
        {"shop_id": shop_id, "billing_month": prev_month}
    )


def _lookup_previous_closing(
    prev_doc: Optional[dict[str, Any]],
    *,
    meter_id: Optional[str],
    meter_name: str,
    meter_type: str,
) -> float:
    """Find the prior month's closing current_reading for a matching meter."""
    if prev_doc is None:
        return 0.0

    prev_meters = prev_doc.get("meters", [])
    if meter_id:
        for pm in prev_meters:
            if pm.get("meter_id") == meter_id:
                return round(float(pm.get("current_reading", 0.0)), 2)

    target_name = meter_name.strip().lower()
    for pm in prev_meters:
        if str(pm.get("meter_name", "")).strip().lower() == target_name:
            return round(float(pm.get("current_reading", 0.0)), 2)

    if meter_type == "main":
        main_meters = [pm for pm in prev_meters if pm.get("meter_type") == "main"]
        if len(main_meters) == 1:
            return round(float(main_meters[0].get("current_reading", 0.0)), 2)

    return 0.0


def _build_carry_forward_meters(
    db: Database,
    shop_id: str,
    billing_month: str,
    agreement_start_month: Optional[str],
    *,
    prev_doc_override: Optional[dict[str, Any]] = None,
    use_prev_override: bool = False,
) -> tuple[list[dict[str, Any]], float, bool]:
    """
    Build zero-initialized meters for billing_month, carrying forward previous_reading
    from the prior month's current_reading when available and >= agreement_start_month.
    Returns (meters, default_rate, had_previous_doc).
    """
    prev_doc = (
        prev_doc_override
        if use_prev_override
        else _find_valid_previous_doc(db, shop_id, billing_month, agreement_start_month)
    )
    if prev_doc is not None and prev_doc.get("meters"):
        default_rate = float(prev_doc.get("unit_rate", DEFAULT_UNIT_RATE))
        carried: list[dict[str, Any]] = []
        for pm in prev_doc["meters"]:
            carried.append(
                compute_meter_entry(
                    meter_id=pm.get("meter_id", "main_1"),
                    meter_name=pm.get("meter_name", "Main Meter Reading - 1"),
                    meter_type=pm.get("meter_type", "main"),
                    previous_reading=float(pm.get("current_reading", 0.0)),
                    current_reading=0.0,
                    unit_rate=float(pm.get("unit_rate", default_rate)),
                )
            )
        return carried, default_rate, True

    default_meter = compute_meter_entry(
        meter_id="main_1",
        meter_name="Main Meter Reading - 1",
        meter_type="main",
        previous_reading=0.0,
        current_reading=0.0,
        unit_rate=DEFAULT_UNIT_RATE,
    )
    return [default_meter], DEFAULT_UNIT_RATE, False


def _build_eb_template_for_shop(
    db: Database,
    shop: dict[str, Any],
    billing_month: str,
    *,
    prev_doc_override: Optional[dict[str, Any]] = None,
    use_prev_override: bool = False,
) -> dict[str, Any]:
    agreement_start = _get_agreement_start_month(shop)
    if _is_before_agreement(billing_month, agreement_start):
        assert agreement_start is not None
        return _build_pre_agreement_record(shop, billing_month, agreement_start)

    meters, default_rate, _ = _build_carry_forward_meters(
        db,
        shop["id"],
        billing_month,
        agreement_start,
        prev_doc_override=prev_doc_override,
        use_prev_override=use_prev_override,
    )
    total_units, total_charges = summarize_eb_meters(meters)
    return {
        "id": "",
        "shop_id": shop["id"],
        "shop_name": shop["shop_name"],
        "billing_month": billing_month,
        "agreement_start_month": agreement_start,
        "eb_active": True,
        "note": None,
        "reading_date": None,
        "meters": meters,
        "total_units": total_units,
        "unit_rate": default_rate,
        "total_eb_charges": total_charges,
        "created_at": None,
        "updated_at": None,
    }


def get_all_eb_readings_for_month(
    db: Database,
    billing_month: Optional[str] = None,
) -> list[dict[str, Any]]:
    """
    Return EB records for all shops for billing_month, enforcing agreement start-date guard
    and auto-populating zero defaults + previous-month closing readings.
    """
    normalized_month = _require_valid_month(billing_month)
    shops = list_shops(db)
    valid_shop_ids = [s["id"] for s in shops]
    if valid_shop_ids:
        db[EB_READINGS_COLLECTION].delete_many({"shop_id": {"$nin": valid_shop_ids}})
    else:
        db[EB_READINGS_COLLECTION].delete_many({})
    prev_month = _get_previous_month_str(normalized_month)
    curr_by_shop: dict[str, dict[str, Any]] = {}
    prev_by_shop: dict[str, dict[str, Any]] = {}
    for doc in db[EB_READINGS_COLLECTION].find(
        {"billing_month": {"$in": [normalized_month, prev_month]}}
    ):
        sid = str(doc.get("shop_id") or "")
        bm = doc.get("billing_month")
        if bm == normalized_month:
            curr_by_shop[sid] = doc
        elif bm == prev_month:
            prev_by_shop[sid] = doc

    results: list[dict[str, Any]] = []
    for shop in shops:
        agreement_start = _get_agreement_start_month(shop)
        if _is_before_agreement(normalized_month, agreement_start):
            assert agreement_start is not None
            results.append(
                _build_pre_agreement_record(shop, normalized_month, agreement_start)
            )
            continue

        existing = curr_by_shop.get(shop["id"])
        if existing is not None:
            results.append(
                _attach_agreement_meta(serialize_eb_reading(existing), agreement_start)
            )
        else:
            prev_doc = prev_by_shop.get(shop["id"])
            if prev_doc is not None and _is_before_agreement(prev_month, agreement_start):
                prev_doc = None
            results.append(
                _build_eb_template_for_shop(
                    db,
                    shop,
                    normalized_month,
                    prev_doc_override=prev_doc,
                    use_prev_override=True,
                )
            )
    return results


def get_eb_readings(
    db: Database,
    shop_id: str,
    billing_month: Optional[str] = None,
) -> list[dict[str, Any]]:
    """
    Fetch EB readings for a shop. Enforces agreement start-date guard when billing_month
    is specified and returns an editable template when no record exists yet.
    """
    shop = get_shop_by_id(db, shop_id)
    agreement_start = _get_agreement_start_month(shop)
    cleaned = clean_optional_billing_month(billing_month)
    if cleaned is None:
        cursor = db[EB_READINGS_COLLECTION].find({"shop_id": shop_id}).sort(
            "billing_month", ASCENDING
        )
        return [
            _attach_agreement_meta(serialize_eb_reading(doc), agreement_start)
            for doc in cursor
        ]

    normalized_month = _require_valid_month(cleaned)
    if _is_before_agreement(normalized_month, agreement_start):
        assert agreement_start is not None
        return [_build_pre_agreement_record(shop, normalized_month, agreement_start)]

    existing = db[EB_READINGS_COLLECTION].find_one(
        {"shop_id": shop_id, "billing_month": normalized_month}
    )
    if existing is not None:
        return [_attach_agreement_meta(serialize_eb_reading(existing), agreement_start)]
    return [_build_eb_template_for_shop(db, shop, normalized_month)]


def upsert_eb_readings(
    db: Database,
    shop_id: str,
    payload: EBReadingUpsert,
) -> dict[str, Any]:
    """
    Create or replace monthly EB meter readings for a shop, enforcing agreement_date start
    and auto-populating omitted previous_reading values from the prior month's closing reading.
    """
    ensure_eb_indexes(db)
    shop = get_shop_by_id(db, shop_id)
    normalized_month = _require_valid_month(payload.billing_month)
    agreement_start = _get_agreement_start_month(shop)
    if _is_before_agreement(normalized_month, agreement_start):
        raise ValidationError(
            f"Agreement for '{shop['shop_name']}' starts from {agreement_start}. "
            f"Cannot record EB readings for {normalized_month}."
        )

    prev_doc = _find_valid_previous_doc(db, shop_id, normalized_month, agreement_start)

    meters: list[dict[str, Any]] = []
    main_counter = 1
    for item in payload.meters:
        if item.meter_id:
            meter_id = item.meter_id
        elif item.meter_type == "main":
            meter_id = f"main_{main_counter}"
            main_counter += 1
        else:
            meter_id = generate_sub_meter_id()

        prev_val = (
            item.previous_reading
            if item.previous_reading is not None
            else _lookup_previous_closing(
                prev_doc,
                meter_id=meter_id,
                meter_name=item.meter_name,
                meter_type=item.meter_type,
            )
        )
        rate = item.unit_rate if item.unit_rate is not None else payload.unit_rate
        meters.append(
            compute_meter_entry(
                meter_id=meter_id,
                meter_name=item.meter_name,
                meter_type=item.meter_type,
                previous_reading=prev_val,
                current_reading=item.current_reading,
                unit_rate=rate,
            )
        )

    existing = db[EB_READINGS_COLLECTION].find_one(
        {"shop_id": shop_id, "billing_month": normalized_month}
    )
    doc = build_eb_document(
        shop_id=shop_id,
        shop_name=shop["shop_name"],
        billing_month=normalized_month,
        meters=meters,
        unit_rate=payload.unit_rate,
        reading_date=payload.reading_date,
    )

    if existing is not None:
        doc["created_at"] = existing.get("created_at", doc["created_at"])
        db[EB_READINGS_COLLECTION].update_one({"_id": existing["_id"]}, {"$set": doc})
        saved = db[EB_READINGS_COLLECTION].find_one({"_id": existing["_id"]})
    else:
        res = db[EB_READINGS_COLLECTION].insert_one(doc)
        saved = db[EB_READINGS_COLLECTION].find_one({"_id": res.inserted_id})

    assert saved is not None
    serialized = _attach_agreement_meta(serialize_eb_reading(saved), agreement_start)
    sync_eb_charges_for_month(db, shop_id, normalized_month, serialized["total_eb_charges"])
    return serialized


def add_sub_meter(
    db: Database,
    shop_id: str,
    payload: SubMeterCreate,
) -> dict[str, Any]:
    """Dynamically add a sub-meter for a shop & billing month and sync monthly_bills."""
    ensure_eb_indexes(db)
    shop = get_shop_by_id(db, shop_id)
    normalized_month = _require_valid_month(payload.billing_month)
    agreement_start = _get_agreement_start_month(shop)
    if _is_before_agreement(normalized_month, agreement_start):
        raise ValidationError(
            f"Agreement for '{shop['shop_name']}' starts from {agreement_start}. "
            f"Cannot add EB sub-meter for {normalized_month}."
        )

    existing = db[EB_READINGS_COLLECTION].find_one(
        {"shop_id": shop_id, "billing_month": normalized_month}
    )
    prev_doc = _find_valid_previous_doc(db, shop_id, normalized_month, agreement_start)

    default_rate = (
        float(existing.get("unit_rate", DEFAULT_UNIT_RATE))
        if existing is not None
        else (
            float(prev_doc.get("unit_rate", DEFAULT_UNIT_RATE))
            if prev_doc is not None
            else DEFAULT_UNIT_RATE
        )
    )
    rate = payload.unit_rate if payload.unit_rate is not None else default_rate
    prev_val = (
        payload.previous_reading
        if payload.previous_reading is not None
        else _lookup_previous_closing(
            prev_doc,
            meter_id=None,
            meter_name=payload.meter_name,
            meter_type="sub",
        )
    )

    new_meter = compute_meter_entry(
        meter_id=generate_sub_meter_id(),
        meter_name=payload.meter_name,
        meter_type="sub",
        previous_reading=prev_val,
        current_reading=payload.current_reading,
        unit_rate=rate,
    )

    if existing is not None:
        meters = list(existing.get("meters", []))
        meters.append(new_meter)
        total_units, total_charges = summarize_eb_meters(meters)
        db[EB_READINGS_COLLECTION].update_one(
            {"_id": existing["_id"]},
            {
                "$set": {
                    "meters": meters,
                    "total_units": total_units,
                    "total_eb_charges": total_charges,
                    "updated_at": utc_now(),
                }
            },
        )
        saved = db[EB_READINGS_COLLECTION].find_one({"_id": existing["_id"]})
    else:
        carried_meters, _, had_prev = _build_carry_forward_meters(
            db, shop_id, normalized_month, agreement_start
        )
        meters = (carried_meters + [new_meter]) if had_prev else [new_meter]
        doc = build_eb_document(
            shop_id=shop_id,
            shop_name=shop["shop_name"],
            billing_month=normalized_month,
            meters=meters,
            unit_rate=rate,
        )
        res = db[EB_READINGS_COLLECTION].insert_one(doc)
        saved = db[EB_READINGS_COLLECTION].find_one({"_id": res.inserted_id})

    assert saved is not None
    serialized = _attach_agreement_meta(serialize_eb_reading(saved), agreement_start)
    sync_eb_charges_for_month(db, shop_id, normalized_month, serialized["total_eb_charges"])
    return serialized


def update_sub_meter(
    db: Database,
    shop_id: str,
    meter_id: str,
    payload: SubMeterUpdate,
) -> dict[str, Any]:
    """
    Update a specific meter's readings or unit_rate and recalculate EB + bill totals.
    If no document exists yet for billing_month, materializes the carry-forward template first.
    """
    ensure_eb_indexes(db)
    shop = get_shop_by_id(db, shop_id)
    normalized_month = _require_valid_month(payload.billing_month)
    agreement_start = _get_agreement_start_month(shop)
    if _is_before_agreement(normalized_month, agreement_start):
        raise ValidationError(
            f"Agreement for '{shop['shop_name']}' starts from {agreement_start}. "
            f"Cannot update EB readings for {normalized_month}."
        )

    existing = db[EB_READINGS_COLLECTION].find_one(
        {"shop_id": shop_id, "billing_month": normalized_month}
    )

    if existing is None:
        meters, default_rate, _ = _build_carry_forward_meters(
            db, shop_id, normalized_month, agreement_start
        )
    else:
        meters = list(existing.get("meters", []))
        default_rate = float(existing.get("unit_rate", DEFAULT_UNIT_RATE))

    updated_meters: list[dict[str, Any]] = []
    found = False
    for meter in meters:
        if meter.get("meter_id") == meter_id:
            found = True
            updated_meters.append(
                compute_meter_entry(
                    meter_id=meter_id,
                    meter_name=payload.meter_name or meter["meter_name"],
                    meter_type=meter.get("meter_type", "sub"),
                    previous_reading=(
                        payload.previous_reading
                        if payload.previous_reading is not None
                        else meter["previous_reading"]
                    ),
                    current_reading=(
                        payload.current_reading
                        if payload.current_reading is not None
                        else meter["current_reading"]
                    ),
                    unit_rate=(
                        payload.unit_rate
                        if payload.unit_rate is not None
                        else meter.get("unit_rate", default_rate)
                    ),
                )
            )
        else:
            updated_meters.append(meter)

    if not found:
        raise ResourceNotFoundError(
            f"Meter '{meter_id}' not found for shop '{shop_id}' in '{normalized_month}'."
        )

    if existing is not None:
        total_units, total_charges = summarize_eb_meters(updated_meters)
        db[EB_READINGS_COLLECTION].update_one(
            {"_id": existing["_id"]},
            {
                "$set": {
                    "meters": updated_meters,
                    "total_units": total_units,
                    "total_eb_charges": total_charges,
                    "updated_at": utc_now(),
                }
            },
        )
        saved = db[EB_READINGS_COLLECTION].find_one({"_id": existing["_id"]})
    else:
        doc = build_eb_document(
            shop_id=shop_id,
            shop_name=shop["shop_name"],
            billing_month=normalized_month,
            meters=updated_meters,
            unit_rate=default_rate,
        )
        res = db[EB_READINGS_COLLECTION].insert_one(doc)
        saved = db[EB_READINGS_COLLECTION].find_one({"_id": res.inserted_id})

    assert saved is not None
    serialized = _attach_agreement_meta(serialize_eb_reading(saved), agreement_start)
    sync_eb_charges_for_month(db, shop_id, normalized_month, serialized["total_eb_charges"])
    return serialized


def delete_sub_meter(
    db: Database,
    shop_id: str,
    meter_id: str,
    billing_month: str,
) -> dict[str, Any]:
    """Delete a meter from a shop's monthly EB document and recalculate totals."""
    shop = get_shop_by_id(db, shop_id)
    normalized_month = _require_valid_month(billing_month)
    agreement_start = _get_agreement_start_month(shop)

    existing = db[EB_READINGS_COLLECTION].find_one(
        {"shop_id": shop_id, "billing_month": normalized_month}
    )
    if existing is None:
        raise ResourceNotFoundError(
            f"No EB readings found for shop '{shop_id}' in '{normalized_month}'."
        )

    meters = list(existing.get("meters", []))
    remaining = [m for m in meters if m.get("meter_id") != meter_id]
    if len(remaining) == len(meters):
        raise ResourceNotFoundError(
            f"Meter '{meter_id}' not found for shop '{shop_id}' in '{normalized_month}'."
        )

    total_units, total_charges = summarize_eb_meters(remaining)
    db[EB_READINGS_COLLECTION].update_one(
        {"_id": existing["_id"]},
        {
            "$set": {
                "meters": remaining,
                "total_units": total_units,
                "total_eb_charges": total_charges,
                "updated_at": utc_now(),
            }
        },
    )
    saved = db[EB_READINGS_COLLECTION].find_one({"_id": existing["_id"]})
    assert saved is not None
    serialized = _attach_agreement_meta(serialize_eb_reading(saved), agreement_start)
    sync_eb_charges_for_month(db, shop_id, normalized_month, serialized["total_eb_charges"])
    return serialized
