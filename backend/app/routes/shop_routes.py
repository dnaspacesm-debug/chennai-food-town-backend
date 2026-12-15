from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query, status
from pymongo import DESCENDING
from pymongo.database import Database

from ..database.connection import get_database
from ..middleware.rbac import require_permission
from ..models.bill_model import MONTHLY_BILLS_COLLECTION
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
    list_shops,
    update_shop,
)

router = APIRouter(prefix="/shops", tags=["Shops"])


@router.post(
    "",
    response_model=ShopResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("shops", "write"))],
)
def create_shop_endpoint(
    payload: ShopCreate,
    db: Database = Depends(get_database),
) -> ShopResponse:
    """Create a new shop manually with auto-parsed stall numbers and 11-month expiry."""
    return ShopResponse(**create_shop(db, payload))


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
    dependencies=[Depends(require_permission("shops", "write"))],
)
def bulk_delete_shops_endpoint(
    payload: ShopBulkDeleteRequest,
    db: Database = Depends(get_database),
) -> ShopDeleteResponse:
    """Bulk-delete selected shops and cascade-delete their EB readings, bills, and revisions."""
    return ShopDeleteResponse(**delete_shops_bulk(db, payload.shop_ids))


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
    dependencies=[Depends(require_permission("shops", "write"))],
)
def update_shop_endpoint(
    shop_id: str,
    payload: ShopUpdate,
    db: Database = Depends(get_database),
) -> ShopResponse:
    """Update shop details, agreement date, or billing defaults."""
    return ShopResponse(**update_shop(db, shop_id, payload))


@router.delete(
    "/{shop_id}",
    response_model=ShopDeleteResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("shops", "write"))],
)
def delete_shop_endpoint(
    shop_id: str,
    db: Database = Depends(get_database),
) -> ShopDeleteResponse:
    """Delete a shop by ID and cascade-delete all linked EB readings, bills, and revisions."""
    return ShopDeleteResponse(**delete_shop(db, shop_id))

