from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pymongo.database import Database

from ..database.connection import get_database
from ..middleware.rbac import require_permission
from ..schemas.bill_schema import (
    BillGenerateRequest,
    BillGenerateResponse,
    BillHistoryResponse,
    BillProrateRequest,
    BillReportResponse,
    BillResponse,
    BillUpdateRequest,
    SendBillEmailsRequest,
    SendBillEmailsResponse,
)
from ..services.audit_service import log_audit
from ..services.email_service import send_monthly_bill_emails
from ..services.billing_service import (
    generate_bills,
    get_bill_by_id,
    get_bill_history,
    get_bills_report,
    list_bills,
    redo_bill_revision,
    undo_bill_revision,
    update_bill,
)

router = APIRouter(prefix="/bills", tags=["Monthly Bills"])


@router.post(
    "/generate",
    response_model=BillGenerateResponse,
    status_code=status.HTTP_200_OK,
)
def generate_bills_endpoint(
    payload: BillGenerateRequest,
    background_tasks: BackgroundTasks,
    current_user: dict[str, Any] = Depends(require_permission("billing", "write")),
    db: Database = Depends(get_database),
) -> BillGenerateResponse:
    """
    Generate monthly bills for a specific shop or all Active shops,
    auto-carrying forward previous outstandings and surfacing missing-maintenance alerts.
    """
    billing_month, bills, alerts = generate_bills(
        db,
        billing_month=payload.billing_month,
        shop_id=payload.shop_id,
        sales_by_shop=payload.sales_by_shop,
        background_tasks=background_tasks,
        actor_role=current_user["role"],
    )
    log_audit(
        "billing",
        "GENERATE_BILLS",
        f"Generated {len(bills)} bill(s) for {billing_month}",
        current_user,
        target=billing_month,
        db=db,
    )
    return BillGenerateResponse(
        billing_month=billing_month,
        bills_generated=len(bills),
        bills=[BillResponse(**bill) for bill in bills],
        alerts=alerts,
    )


@router.get(
    "",
    response_model=list[BillResponse],
    status_code=status.HTTP_200_OK,
)
def list_bills_endpoint(
    billing_month: Optional[str] = Query(default=None),
    shop_id: Optional[str] = Query(default=None),
    current_user: dict[str, Any] = Depends(require_permission("billing", "view")),
    db: Database = Depends(get_database),
) -> list[BillResponse]:
    """List monthly bills filtered optionally by billing_month and/or shop_id."""
    return [
        BillResponse(**bill)
        for bill in list_bills(
            db,
            billing_month=billing_month,
            shop_id=shop_id,
            actor_role=current_user["role"],
        )
    ]


@router.get(
    "/report",
    response_model=BillReportResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("overview", "view"))],
)
def get_bills_report_endpoint(
    mode: str = Query(default="monthly"),
    month: Optional[str] = Query(default=None),
    year: Optional[str] = Query(default=None),
    start_month: Optional[str] = Query(default=None),
    end_month: Optional[str] = Query(default=None),
    db: Database = Depends(get_database),
) -> BillReportResponse:
    """Return aggregated monthly, yearly, or month-range overview report."""
    try:
        report = get_bills_report(
            db,
            mode=mode,
            month=month,
            year=year,
            start_month=start_month,
            end_month=end_month,
        )
        return BillReportResponse(**report)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post(
    "/send-emails",
    response_model=SendBillEmailsResponse,
    status_code=status.HTTP_200_OK,
)
def send_bill_emails_endpoint(
    payload: SendBillEmailsRequest,
    current_user: dict[str, Any] = Depends(require_permission("billing", "write")),
    db: Database = Depends(get_database),
) -> SendBillEmailsResponse:
    """Send HTML monthly billing statements to selected shops from cft.manage@gmail.com."""
    res = send_monthly_bill_emails(
        db,
        billing_month=payload.billing_month,
        shop_ids=payload.shop_ids,
        template_type=payload.template_type,
    )
    act = "SEND_INVOICE" if payload.template_type == "invoice" else "SEND_STATEMENT"
    log_audit(
        "billing",
        act,
        f"Sent {res.get('sent_count', 0)} {payload.template_type} email(s) for {payload.billing_month}",
        current_user,
        target=payload.billing_month,
        db=db,
    )
    return SendBillEmailsResponse(**res)


@router.get(
    "/{bill_id}",
    response_model=BillResponse,
    status_code=status.HTTP_200_OK,
)
def get_bill_endpoint(
    bill_id: str,
    current_user: dict[str, Any] = Depends(require_permission("billing", "view")),
    db: Database = Depends(get_database),
) -> BillResponse:
    """Get a single monthly bill breakdown by ID."""
    return BillResponse(**get_bill_by_id(db, bill_id, actor_role=current_user["role"]))


@router.patch(
    "/{bill_id}",
    response_model=BillResponse,
    status_code=status.HTTP_200_OK,
)
@router.put(
    "/{bill_id}",
    response_model=BillResponse,
    status_code=status.HTTP_200_OK,
)
def update_bill_endpoint(
    bill_id: str,
    payload: BillUpdateRequest,
    background_tasks: BackgroundTasks,
    current_user: dict[str, Any] = Depends(require_permission("billing", "write")),
    db: Database = Depends(get_database),
) -> BillResponse:
    """Edit monthly sales, billed_days, charges, or payments and recompute all formulas."""
    try:
        updated = update_bill(
            db,
            bill_id,
            payload,
            background_tasks=background_tasks,
            actor_role=current_user["role"],
        )
        set_fields = payload.model_dump(exclude_none=True)
        if set(set_fields.keys()) == {"maintenance"}:
            log_audit(
                "overview",
                "UPDATE_MAINTENANCE",
                f"Saved maintenance ₹{float(payload.maintenance or 0):,.2f} for '{updated.get('shop_name', bill_id)}' ({updated.get('billing_month', '')})",
                current_user,
                target=updated.get("shop_name", bill_id),
                db=db,
            )
        else:
            log_audit(
                "billing",
                "UPDATE_BILL",
                f"Updated billing ledger for '{updated.get('shop_name', bill_id)}' ({updated.get('billing_month', '')})",
                current_user,
                target=updated.get("shop_name", bill_id),
                db=db,
            )
        return BillResponse(**updated)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.put(
    "/{bill_id}/prorate",
    response_model=BillResponse,
    status_code=status.HTTP_200_OK,
)
def prorate_bill_endpoint(
    bill_id: str,
    payload: BillProrateRequest,
    background_tasks: BackgroundTasks,
    current_user: dict[str, Any] = Depends(require_permission("billing", "write")),
    db: Database = Depends(get_database),
) -> BillResponse:
    """Update active billed_days (up-to-date) and optional sales, recomputing pro-rated rent vs rev-share."""
    try:
        update_payload = BillUpdateRequest(
            billed_days=payload.billed_days,
            monthly_sales=payload.monthly_sales,
        )
        updated = update_bill(
            db,
            bill_id,
            update_payload,
            background_tasks=background_tasks,
            actor_role=current_user["role"],
        )
        log_audit(
            "billing",
            "PRORATE_BILL",
            f"Updated billed days ({updated.get('billed_days')}/{updated.get('total_days_in_month')}) for '{updated.get('shop_name', bill_id)}' ({updated.get('billing_month', '')})",
            current_user,
            target=updated.get("shop_name", bill_id),
            db=db,
        )
        return BillResponse(**updated)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get(
    "/{bill_id}/history",
    response_model=BillHistoryResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("billing", "view"))],
)
def get_bill_history_endpoint(
    bill_id: str,
    db: Database = Depends(get_database),
) -> BillHistoryResponse:
    """Return persistent undo/redo availability and step counts for a bill."""
    return BillHistoryResponse(**get_bill_history(db, bill_id))


@router.post(
    "/{bill_id}/undo",
    response_model=BillResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("billing", "write"))],
)
def undo_bill_endpoint(
    bill_id: str,
    db: Database = Depends(get_database),
) -> BillResponse:
    """Undo the last edit for this bill using MongoDB-persisted snapshots."""
    try:
        return BillResponse(**undo_bill_revision(db, bill_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post(
    "/{bill_id}/redo",
    response_model=BillResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_permission("billing", "write"))],
)
def redo_bill_endpoint(
    bill_id: str,
    db: Database = Depends(get_database),
) -> BillResponse:
    """Redo a previously undone edit for this bill using MongoDB-persisted snapshots."""
    try:
        return BillResponse(**redo_bill_revision(db, bill_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

