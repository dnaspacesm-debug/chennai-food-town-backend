from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query, status
from pymongo import DESCENDING
from pymongo.database import Database

from ..database.connection import get_database
from ..middleware.rbac import require_permission
from ..models.bill_model import MONTHLY_BILLS_COLLECTION
from ..services.audit_service import log_audit
from ..services.billing_service import ADVANCE_ALERT_ROLES, evaluate_advance_threshold
from ..schemas.shop_schema import (
    ShopBulkDeleteRequest,
    ShopCreate,
    ShopDeleteResponse,
    ShopResponse,
    ShopUpdate,
)
from ..services.shop_service import (
    create_shop,
    delete_shop,
    delete_shops_bulk,
    get_shop_by_id,
    list_deleted_slots,
    list_shops,
    update_shop,
)

router = APIRouter(prefix="/shops", tags=["Shops"])


@router.post(
    "",
    response_model=ShopResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_shop_endpoint(
    payload: ShopCreate,
    current_user: dict[str, Any] = Depends(require_permission("shops", "write")),
    db: Database = Depends(get_database),
) -> ShopResponse:
    """Create a new shop manually with auto-parsed stall numbers and 11-month expiry."""
    created = create_shop(db, payload)
    log_audit(
        "shops",
        "CREATE_SHOP",
        f"Created shop '{created['shop_name']}' ({created.get('shop_numbers_raw') or '-'})",
        current_user,
        target=created["shop_name"],
        db=db,
    )
    return ShopResponse(**created)


@router.get(
    "",
    response_model=list[ShopResponse],
    status_code=status.HTTP_200_OK,
)
def list_shops_endpoint(
    status_filter: Optional[Literal["Active", "Vacated"]] = Query(default=None, alias="status"),
    billing_month: Optional[str] = Query(default=None),
    current_user: dict[str, Any] = Depends(require_permission("shops", "view")),
    db: Database = Depends(get_database),
) -> list[ShopResponse]:
    """List all shops, optionally filtered by agreement status ('Active' or 'Vacated')."""
    shops = list_shops(db, status=status_filter)
    if current_user.get("role") in ADVANCE_ALERT_ROLES and shops:
        bill_query: dict[str, Any] = {}
        if billing_month:
            bill_query["billing_month"] = billing_month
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
    return [ShopResponse(**shop) for shop in shops]


@router.post(
    "/bulk-delete",
    response_model=ShopDeleteResponse,
    status_code=status.HTTP_200_OK,
)
def bulk_delete_shops_endpoint(
    payload: ShopBulkDeleteRequest,
    current_user: dict[str, Any] = Depends(require_permission("shops", "write")),
    db: Database = Depends(get_database),
) -> ShopDeleteResponse:
    """Bulk-delete selected shops and cascade-delete their EB readings, bills, and revisions."""
    res = delete_shops_bulk(db, payload.shop_ids)
    log_audit(
        "shops",
        "BULK_DELETE_SHOPS",
        f"Bulk deleted {res.get('deleted_shops', 0)} shop(s), {res.get('deleted_bills', 0)} bill(s), and {res.get('deleted_eb_records', 0)} EB record(s)",
        current_user,
        db=db,
    )
    return ShopDeleteResponse(**res)


@router.get(
    "/deleted-slots",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("shops", "view"))],
)
def list_deleted_slots_endpoint(
    db: Database = Depends(get_database),
) -> list[dict[str, Any]]:
    """Return last known shop_size metadata for deleted shop numbers."""
    return list_deleted_slots(db)


@router.get(
    "/{shop_id}",
    response_model=ShopResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("shops", "view"))],
)
def get_shop_endpoint(
    shop_id: str,
    db: Database = Depends(get_database),
) -> ShopResponse:
    """Fetch a single shop by ID."""
    return ShopResponse(**get_shop_by_id(db, shop_id))


@router.patch(
    "/{shop_id}",
    response_model=ShopResponse,
    status_code=status.HTTP_200_OK,
)
def update_shop_endpoint(
    shop_id: str,
    payload: ShopUpdate,
    current_user: dict[str, Any] = Depends(require_permission("shops", "write")),
    db: Database = Depends(get_database),
) -> ShopResponse:
    """Update shop details, agreement date, or billing defaults."""
    updated = update_shop(db, shop_id, payload)
    log_audit(
        "shops",
        "UPDATE_SHOP",
        f"Updated shop '{updated['shop_name']}' ({updated.get('shop_numbers_raw') or '-'})",
        current_user,
        target=updated["shop_name"],
        db=db,
    )
    return ShopResponse(**updated)


@router.delete(
    "/{shop_id}",
    response_model=ShopDeleteResponse,
    status_code=status.HTTP_200_OK,
)
def delete_shop_endpoint(
    shop_id: str,
    current_user: dict[str, Any] = Depends(require_permission("shops", "write")),
    db: Database = Depends(get_database),
) -> ShopDeleteResponse:
    """Delete a shop by ID and cascade-delete all linked EB readings, bills, and revisions."""
    res = delete_shop(db, shop_id)
    log_audit(
        "shops",
        "DELETE_SHOP",
        f"Deleted shop (id: {shop_id}) and linked EB/billing records",
        current_user,
        target=shop_id,
        db=db,
    )
    return ShopDeleteResponse(**res)

