from typing import Any, Literal, Optional

from pymongo import ASCENDING
from pymongo.database import Database

from ..database.collections import (
    BILL_REVISIONS_COLLECTION,
    EB_READINGS_COLLECTION,
    MONTHLY_BILLS_COLLECTION,
)
from ..models.common import parse_object_id
from ..models.shop_model import (
    SHOPS_COLLECTION,
    build_shop_document,
    compute_shop_agreement_fields,
    ensure_shop_indexes,
    serialize_shop,
)
from ..schemas.shop_schema import ShopCreate, ShopUpdate
from ..utils.date_helpers import utc_now
from ..utils.parsers import normalize_shop_name, parse_shop_numbers
from .exceptions import ConflictError, ResourceNotFoundError, ValidationError


def _find_shop_by_normalized_name(db: Database, shop_name: str) -> Optional[dict[str, Any]]:
    target_norm = normalize_shop_name(shop_name)
    for doc in db[SHOPS_COLLECTION].find():
        if normalize_shop_name(doc.get("shop_name")) == target_norm:
            return doc
    return None


def _sync_dynamic_status_if_needed(db: Database, doc: dict[str, Any]) -> dict[str, Any]:
    serialized = serialize_shop(doc)
    if (
        doc.get("agreement_status") != serialized["agreement_status"]
        or doc.get("agreement_expiry_date") != serialized["agreement_expiry_date"]
    ):
        db[SHOPS_COLLECTION].update_one(
            {"_id": doc["_id"]},
            {
                "$set": {
                    "agreement_status": serialized["agreement_status"],
                    "agreement_expiry_date": serialized["agreement_expiry_date"],
                    "updated_at": utc_now(),
                }
            },
        )
    return serialized


def _find_shop_by_normalized_number(
    db: Database, shop_numbers_raw: str
) -> Optional[dict[str, Any]]:
    incoming_nums = {n.lower() for n in parse_shop_numbers(shop_numbers_raw)}
    if not incoming_nums:
        return None
    for doc in db[SHOPS_COLLECTION].find():
        doc_nums = {
            n.lower()
            for n in (doc.get("shop_numbers") or parse_shop_numbers(doc.get("shop_numbers_raw")))
        }
        if incoming_nums & doc_nums:
            return doc
    return None


def create_shop(db: Database, payload: ShopCreate) -> dict[str, Any]:
    """Create a new shop record after checking for duplicate shop numbers and names."""
    ensure_shop_indexes(db)
    existing_by_num = _find_shop_by_normalized_number(db, payload.shop_numbers_raw)
    if existing_by_num is not None:
        raise ValidationError("A shop with this shop number already exists.")
    existing = _find_shop_by_normalized_name(db, payload.shop_name)
    if existing is not None:
        raise ConflictError(f"Shop with name '{payload.shop_name}' already exists.")

    doc = build_shop_document(
        sno=payload.sno,
        shop_name=payload.shop_name,
        shop_numbers_raw=payload.shop_numbers_raw,
        agreement_date=payload.agreement_date,
        gst_number=payload.gst_number,
        owner_name=payload.owner_name,
        owner_id_proof=payload.owner_id_proof,
        address=payload.address,
        contact_number=payload.contact_number,
        email_id=payload.email_id,
        menu_highlights=payload.menu_highlights,
        shop_size=payload.shop_size,
        advance_amount=payload.advance_amount,
        fixed_rs_licensing_fee=payload.fixed_rs_licensing_fee,
        revenue_share_percent=payload.revenue_share_percent,
        default_gst_licensing_fee=payload.default_gst_licensing_fee,
        default_maintenance=payload.default_maintenance,
        aliases=payload.aliases,
    )
    result = db[SHOPS_COLLECTION].insert_one(doc)
    created_nums = [int(n) for n in (doc.get("shop_numbers") or []) if str(n).isdigit()]
    if created_nums:
        db["deleted_slots"].delete_many({"shop_number": {"$in": created_nums}})
    created = db[SHOPS_COLLECTION].find_one({"_id": result.inserted_id})
    assert created is not None
    return serialize_shop(created)


def list_shops(
    db: Database,
    status: Optional[Literal["Active", "Vacated"]] = None,
) -> list[dict[str, Any]]:
    """Return all shops, refreshing 11-month agreement status dynamically."""
    cursor = db[SHOPS_COLLECTION].find().sort([("sno", ASCENDING), ("shop_name", ASCENDING)])
    shops = [_sync_dynamic_status_if_needed(db, doc) for doc in cursor]
    if status is not None:
        shops = [shop for shop in shops if shop["agreement_status"] == status]
    return shops


def get_shop_by_id(db: Database, shop_id: str) -> dict[str, Any]:
    """Fetch a single shop by ObjectId string and refresh its agreement status."""
    try:
        oid = parse_object_id(shop_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    doc = db[SHOPS_COLLECTION].find_one({"_id": oid})
    if doc is None:
        raise ResourceNotFoundError(f"Shop '{shop_id}' not found.")
    return _sync_dynamic_status_if_needed(db, doc)


def update_shop(db: Database, shop_id: str, payload: ShopUpdate) -> dict[str, Any]:
    """Update shop master details and recompute agreement expiry/status if needed."""
    try:
        oid = parse_object_id(shop_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    existing = db[SHOPS_COLLECTION].find_one({"_id": oid})
    if existing is None:
        raise ResourceNotFoundError(f"Shop '{shop_id}' not found.")

    updates = payload.model_dump(exclude_unset=True)
    # Shop Number and SNo are immutable primary identifiers after creation
    for immutable_key in ("sno", "shop_numbers_raw", "shop_numbers", "shop_number"):
        updates.pop(immutable_key, None)
    if not updates:
        return _sync_dynamic_status_if_needed(db, existing)

    if "shop_name" in updates:
        new_name = updates["shop_name"].strip()
        dup = _find_shop_by_normalized_name(db, new_name)
        if dup is not None and dup["_id"] != oid:
            raise ConflictError(f"Shop with name '{new_name}' already exists.")
        updates["shop_name"] = new_name

    if "agreement_date" in updates:
        agreement_iso, expiry_iso, status = compute_shop_agreement_fields(
            updates["agreement_date"]
        )
        updates["agreement_date"] = agreement_iso
        updates["agreement_expiry_date"] = expiry_iso
        updates["agreement_status"] = status

    if "aliases" in updates and updates["aliases"] is not None:
        updates["aliases"] = list(dict.fromkeys(a.strip() for a in updates["aliases"] if a.strip()))

    for money_field in (
        "advance_amount",
        "fixed_rs_licensing_fee",
        "default_gst_licensing_fee",
        "default_maintenance",
    ):
        if money_field in updates and updates[money_field] is not None:
            updates[money_field] = round(float(updates[money_field]), 2)

    updates["updated_at"] = utc_now()
    db[SHOPS_COLLECTION].update_one({"_id": oid}, {"$set": updates})
    updated = db[SHOPS_COLLECTION].find_one({"_id": oid})
    assert updated is not None
    return _sync_dynamic_status_if_needed(db, updated)


def _build_id_candidates(shop_ids: list[str]) -> list[Any]:
    """Return both string and ObjectId variants for shop_ids so Mongo queries match either type."""
    from bson import ObjectId

    candidates: list[Any] = []
    seen: set[tuple[type, str]] = set()
    for raw_id in shop_ids:
        sid = str(raw_id).strip()
        if not sid:
            continue
        if (str, sid) not in seen:
            candidates.append(sid)
            seen.add((str, sid))
        if ObjectId.is_valid(sid):
            oid = ObjectId(sid)
            if (ObjectId, str(oid)) not in seen:
                candidates.append(oid)
                seen.add((ObjectId, str(oid)))
    return candidates


def _cascade_delete_shop_dependents(
    db: Database,
    shop_ids: list[str],
) -> tuple[int, int, int]:
    """Delete all eb_readings, monthly_bills, and bill_revisions belonging to shop_ids."""
    id_candidates = _build_id_candidates(shop_ids)
    if not id_candidates:
        return 0, 0, 0
    eb_res = db[EB_READINGS_COLLECTION].delete_many({"shop_id": {"$in": id_candidates}})
    bills_res = db[MONTHLY_BILLS_COLLECTION].delete_many({"shop_id": {"$in": id_candidates}})
    rev_res = db[BILL_REVISIONS_COLLECTION].delete_many({"shop_id": {"$in": id_candidates}})
    return (
        int(eb_res.deleted_count),
        int(bills_res.deleted_count),
        int(rev_res.deleted_count),
    )


DELETED_SLOTS_COLLECTION = "deleted_slots"


def _save_deleted_slot_metadata(db: Database, shops: list[dict[str, Any]]) -> None:
    """Persist each deleted shop's last known shop_size keyed by shop_number."""
    if not shops:
        return
    now = utc_now()
    for shop in shops:
        shop_size = str(shop.get("shop_size") or "").strip()
        nums: list[int] = []
        for n in shop.get("shop_numbers") or []:
            digits = "".join(ch for ch in str(n) if ch.isdigit())
            if digits:
                nums.append(int(digits))
        if not nums and shop.get("sno"):
            try:
                nums.append(int(shop["sno"]))
            except (TypeError, ValueError):
                pass
        for num in dict.fromkeys(nums):
            db[DELETED_SLOTS_COLLECTION].update_one(
                {"shop_number": num},
                {
                    "$set": {
                        "shop_number": num,
                        "last_shop_size": shop_size,
                        "updated_at": now,
                    }
                },
                upsert=True,
            )


def list_deleted_slots(db: Database) -> list[dict[str, Any]]:
    """Return all saved deleted-slot metadata records sorted by shop_number."""
    cursor = db[DELETED_SLOTS_COLLECTION].find({}, {"_id": 0, "shop_number": 1, "last_shop_size": 1}).sort("shop_number", 1)
    return [
        {
            "shop_number": int(doc["shop_number"]),
            "last_shop_size": str(doc.get("last_shop_size") or ""),
        }
        for doc in cursor
        if doc.get("shop_number") is not None
    ]


def delete_shop(db: Database, shop_id: str) -> dict[str, Any]:
    """Delete a shop document by string or ObjectId _id and cascade-delete dependent records."""
    cleaned_id = shop_id.strip()
    id_candidates = _build_id_candidates([cleaned_id])
    if not id_candidates:
        raise ValidationError("A valid shop_id must be provided.")

    existing_doc = db[SHOPS_COLLECTION].find_one({"_id": {"$in": id_candidates}})
    if existing_doc is None:
        raise ResourceNotFoundError(f"Shop '{shop_id}' not found.")

    _save_deleted_slot_metadata(db, [existing_doc])

    result = db[SHOPS_COLLECTION].delete_one({"_id": {"$in": id_candidates}})
    if result.deleted_count == 0:
        raise ResourceNotFoundError(f"Shop '{shop_id}' not found.")

    deleted_eb, deleted_bills, deleted_revisions = _cascade_delete_shop_dependents(
        db, [cleaned_id]
    )
    deleted_shops = int(result.deleted_count)
    return {
        "status": "deleted",
        "id": cleaned_id,
        "deleted_count": deleted_shops,
        "deleted_eb": deleted_eb,
        "deleted_shops": deleted_shops,
        "deleted_eb_records": deleted_eb,
        "deleted_bills": deleted_bills,
        "deleted_revisions": deleted_revisions,
    }


def delete_shops_bulk(db: Database, shop_ids: list[str]) -> dict[str, Any]:
    """Bulk-delete shops (string or ObjectId _id) and cascade-delete linked EB, billing, and revision records."""
    unique_ids = list(dict.fromkeys(sid.strip() for sid in shop_ids if sid and sid.strip()))
    if not unique_ids:
        raise ValidationError("At least one valid shop_id must be provided.")

    id_candidates = _build_id_candidates(unique_ids)
    existing_docs = list(db[SHOPS_COLLECTION].find({"_id": {"$in": id_candidates}}))
    if not existing_docs:
        raise ResourceNotFoundError("No matching shops found to delete.")

    _save_deleted_slot_metadata(db, existing_docs)

    shop_res = db[SHOPS_COLLECTION].delete_many({"_id": {"$in": id_candidates}})
    if shop_res.deleted_count == 0:
        raise ResourceNotFoundError("No matching shops found to delete.")

    deleted_eb, deleted_bills, deleted_revisions = _cascade_delete_shop_dependents(
        db, unique_ids
    )
    deleted_shops = int(shop_res.deleted_count)
    return {
        "status": "deleted",
        "id": None,
        "deleted_count": deleted_shops,
        "deleted_eb": deleted_eb,
        "deleted_shops": deleted_shops,
        "deleted_eb_records": deleted_eb,
        "deleted_bills": deleted_bills,
        "deleted_revisions": deleted_revisions,
    }

