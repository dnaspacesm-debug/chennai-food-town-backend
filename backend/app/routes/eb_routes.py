from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, status
from pymongo.database import Database

from ..database.connection import get_database
from ..middleware.rbac import require_permission
from ..schemas.eb_schema import (
    DateWiseEBCreate,
    EBReadingResponse,
    EBReadingUpsert,
    SubMeterCreate,
    SubMeterUpdate,
)
from ..services.audit_service import log_audit
from ..services.eb_service import (
    add_sub_meter,
    delete_sub_meter,
    get_all_eb_readings_for_month,
    get_eb_readings,
    get_previous_eb_reading_before_date,
    save_date_wise_eb_reading,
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
    "/previous-reading",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("eb", "view"))],
)
def get_previous_reading_endpoint(
    shop_id: str = Query(..., min_length=1),
    from_date: str = Query(..., min_length=10),
    meter_id: Optional[str] = Query(default=None),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Fetch the latest saved EB closing reading strictly before `from_date`."""
    return get_previous_eb_reading_before_date(
        db,
        shop_id=shop_id,
        from_date=from_date,
        meter_id=meter_id,
    )


@router.post(
    "/date-wise",
    status_code=status.HTTP_200_OK,
)
def save_date_wise_eb_endpoint(
    payload: DateWiseEBCreate,
    current_user: dict[str, Any] = Depends(require_permission("eb", "write")),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Save a date-range EB reading, auto-calculate units/amount, and sync monthly billing."""
    res = save_date_wise_eb_reading(db, payload)
    from_fmt = date.fromisoformat(res["from_date"]).strftime("%d-%b-%Y")
    to_fmt = date.fromisoformat(res["to_date"]).strftime("%d-%b-%Y")
    shop_nums = res.get("shop_numbers") or []
    shop_label = f"{shop_nums[0]} ({res['shop_name']})" if shop_nums else res["shop_name"]
    log_audit(
        "eb",
        "UPDATE_EB",
        f"Updated {shop_label} EB ({from_fmt} to {to_fmt}, {res['days_count']} days): {res['consumed_units']:.2f} units = ₹{res['eb_amount']:,.2f}",
        current_user,
        target=res["shop_name"],
        db=db,
    )
    return res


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
)
def upsert_eb_readings_endpoint(
    shop_id: str,
    payload: EBReadingUpsert,
    current_user: dict[str, Any] = Depends(require_permission("eb", "write")),
    db: Database = Depends(get_database),
) -> EBReadingResponse:
    """Upsert monthly main/sub meter readings and sync monthly_bills."""
    res = upsert_eb_readings(db, shop_id, payload)
    log_audit(
        "eb",
        "UPDATE_EB",
        f"Saved EB readings for '{res.get('shop_name', shop_id)}' ({res.get('billing_month', '')}): {res.get('total_units', 0):.2f} units, ₹{res.get('total_eb_charges', 0):,.2f}",
        current_user,
        target=res.get("shop_name", shop_id),
        db=db,
    )
    return EBReadingResponse(**res)


@router.post(
    "/{shop_id}/sub-meters",
    response_model=EBReadingResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_sub_meter_endpoint(
    shop_id: str,
    payload: SubMeterCreate,
    current_user: dict[str, Any] = Depends(require_permission("eb", "write")),
    db: Database = Depends(get_database),
) -> EBReadingResponse:
    """Dynamically add a sub-meter for a shop and billing month, syncing monthly_bills."""
    res = add_sub_meter(db, shop_id, payload)
    log_audit(
        "eb",
        "ADD_SUB_METER",
        f"Added sub-meter '{payload.meter_name}' for '{res.get('shop_name', shop_id)}' ({res.get('billing_month', '')})",
        current_user,
        target=res.get("shop_name", shop_id),
        db=db,
    )
    return EBReadingResponse(**res)


@router.patch(
    "/{shop_id}/sub-meters/{meter_id}",
    response_model=EBReadingResponse,
    status_code=status.HTTP_200_OK,
)
def update_sub_meter_endpoint(
    shop_id: str,
    meter_id: str,
    payload: SubMeterUpdate,
    current_user: dict[str, Any] = Depends(require_permission("eb", "write")),
    db: Database = Depends(get_database),
) -> EBReadingResponse:
    """Edit readings or unit_rate for a specific meter in a billing_month."""
    res = update_sub_meter(db, shop_id, meter_id, payload)
    log_audit(
        "eb",
        "UPDATE_EB",
        f"Updated meter reading for '{res.get('shop_name', shop_id)}' ({res.get('billing_month', '')}): {res.get('total_units', 0):.2f} units, ₹{res.get('total_eb_charges', 0):,.2f}",
        current_user,
        target=res.get("shop_name", shop_id),
        db=db,
    )
    return EBReadingResponse(**res)


@router.delete(
    "/{shop_id}/sub-meters/{meter_id}",
    response_model=EBReadingResponse,
    status_code=status.HTTP_200_OK,
)
def delete_sub_meter_endpoint(
    shop_id: str,
    meter_id: str,
    billing_month: str = Query(..., min_length=6),
    current_user: dict[str, Any] = Depends(require_permission("eb", "write")),
    db: Database = Depends(get_database),
) -> EBReadingResponse:
    """Remove a sub-meter in a billing_month and recalculate totals."""
    res = delete_sub_meter(db, shop_id, meter_id, billing_month=billing_month)
    log_audit(
        "eb",
        "DELETE_SUB_METER",
        f"Removed sub-meter from '{res.get('shop_name', shop_id)}' ({res.get('billing_month', billing_month)})",
        current_user,
        target=res.get("shop_name", shop_id),
        db=db,
    )
    return EBReadingResponse(**res)

