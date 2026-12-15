from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from pymongo.database import Database

from ..database.connection import get_database
from ..middleware.rbac import require_permission
from ..schemas.eb_schema import (
    EBReadingResponse,
    EBReadingUpsert,
    SubMeterCreate,
    SubMeterUpdate,
)
from ..services.eb_service import (
    add_sub_meter,
    delete_sub_meter,
    get_all_eb_readings_for_month,
    get_eb_readings,
    update_sub_meter,
    upsert_eb_readings,
)

router = APIRouter(prefix="/eb", tags=["Electricity Readings"])


@router.get(
    "",
    response_model=list[EBReadingResponse],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("eb", "view"))],
)
def get_all_eb_readings_endpoint(
    billing_month: Optional[str] = Query(default=None),
    db: Database = Depends(get_database),
) -> list[EBReadingResponse]:
    """Get EB readings for all shops for billing_month (auto-populating defaults)."""
    return [
        EBReadingResponse(**doc)
        for doc in get_all_eb_readings_for_month(db, billing_month=billing_month)
    ]


@router.get(
    "/{shop_id}",
    response_model=list[EBReadingResponse],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("eb", "view"))],
)
def get_eb_readings_endpoint(
    shop_id: str,
    billing_month: Optional[str] = Query(default=None),
    db: Database = Depends(get_database),
) -> list[EBReadingResponse]:
    """Get EB readings for a shop, optionally filtered by billing_month (YYYY-MM)."""
    return [
        EBReadingResponse(**doc)
        for doc in get_eb_readings(db, shop_id, billing_month=billing_month)
    ]


@router.post(
    "/{shop_id}/readings",
    response_model=EBReadingResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("eb", "write"))],
)
def upsert_eb_readings_endpoint(
    shop_id: str,
    payload: EBReadingUpsert,
    db: Database = Depends(get_database),
) -> EBReadingResponse:
    """Upsert monthly main/sub meter readings and sync monthly_bills."""
    return EBReadingResponse(**upsert_eb_readings(db, shop_id, payload))


@router.post(
    "/{shop_id}/sub-meters",
    response_model=EBReadingResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("eb", "write"))],
)
def add_sub_meter_endpoint(
    shop_id: str,
    payload: SubMeterCreate,
    db: Database = Depends(get_database),
) -> EBReadingResponse:
    """Dynamically add a sub-meter for a shop and billing month, syncing monthly_bills."""
    return EBReadingResponse(**add_sub_meter(db, shop_id, payload))


@router.patch(
    "/{shop_id}/sub-meters/{meter_id}",
    response_model=EBReadingResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("eb", "write"))],
)
def update_sub_meter_endpoint(
    shop_id: str,
    meter_id: str,
    payload: SubMeterUpdate,
    db: Database = Depends(get_database),
) -> EBReadingResponse:
    """Edit readings or unit_rate for a specific meter in a billing_month."""
    return EBReadingResponse(**update_sub_meter(db, shop_id, meter_id, payload))


@router.delete(
    "/{shop_id}/sub-meters/{meter_id}",
    response_model=EBReadingResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("eb", "write"))],
)
def delete_sub_meter_endpoint(
    shop_id: str,
    meter_id: str,
    billing_month: str = Query(..., min_length=6),
    db: Database = Depends(get_database),
) -> EBReadingResponse:
    """Remove a sub-meter in a billing_month and recalculate totals."""
    return EBReadingResponse(
        **delete_sub_meter(db, shop_id, meter_id, billing_month=billing_month)
    )

