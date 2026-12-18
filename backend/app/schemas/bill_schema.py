from datetime import datetime
from typing import Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class BillGenerateRequest(BaseModel):
    """Request body to generate monthly bills for a shop or all Active shops."""

    billing_month: Optional[str] = Field(default=None)
    shop_id: Optional[str] = None
    sales_by_shop: dict[str, float] = Field(default_factory=dict)


class BillUpdateRequest(BaseModel):
    """Payload to update monthly sales, charges, or payment ledger values."""

    monthly_sales: Optional[float] = Field(default=None, ge=0.0)
    rs_licensing_fee: Optional[float] = Field(default=None, ge=0.0)
    gst_licensing_fee: Optional[float] = Field(default=None, ge=0.0)
    maintenance: Optional[float] = Field(default=None, ge=0.0)
    eb_charges: Optional[float] = Field(default=None, ge=0.0)
    previous_outstandings: Optional[float] = Field(default=None, ge=0.0)
    eb_paid_online: Optional[float] = Field(default=None)
    paid_acc_and_cash: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("paid_acc_and_cash", "paid_acc_cash"),
    )
    paid_gst: Optional[float] = Field(default=None)
    billed_days: Optional[int] = Field(default=None, ge=1, le=31)


class BillProrateRequest(BaseModel):
    """Payload to update active billed days (up-to-date) and optional sales."""

    billed_days: int = Field(..., ge=1, le=31)
    monthly_sales: Optional[float] = Field(default=None, ge=0.0)


class BillResponse(BaseModel):
    """Serialized monthly bill and ledger document."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    sno: Optional[int] = None
    shop_id: str
    shop_name: str
    shop_numbers: list[str] = Field(default_factory=list)
    billing_month: str
    monthly_sales: float = 0.0
    fixed_rs_licensing_fee: float = 0.0
    revenue_share_percent: float = 0.0
    revenue_share_amount: float = 0.0
    total_days_in_month: int = 30
    billed_days: int = 30
    prorated_rent: float = 0.0
    effective_rent: float = 0.0
    rs_licensing_fee: float = 0.0
    gst_licensing_fee: float = 0.0
    gst_18_percent: float = 0.0
    cash_amount: float = 0.0
    maintenance: Optional[float] = None
    maintenance_missing_alert: bool = False
    alert_message: Optional[str] = None
    eb_charges: float = 0.0
    monthly_total: float = 0.0
    previous_outstandings: float = 0.0
    eb_paid_online: float = 0.0
    paid_acc_and_cash: float = 0.0
    paid_gst: float = 0.0
    total_balance: float = 0.0
    advance_amount: float = 0.0
    advance_50_threshold: float = 0.0
    exceeds_50_percent_advance: bool = False
    advance_50_alert_sent: bool = False
    advance_50_alert_sent_at: Optional[str] = None
    can_undo: bool = False
    can_redo: bool = False
    current_step: int = 1
    total_steps: int = 1
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class BillHistoryResponse(BaseModel):
    """Undo/Redo revision availability and step counter for a single bill."""

    can_undo: bool
    can_redo: bool
    current_step: int
    total_steps: int


class BillGenerateResponse(BaseModel):
    """Response returned when generating monthly bills."""

    billing_month: str
    bills_generated: int
    bills: list[BillResponse] = Field(default_factory=list)
    alerts: list[str] = Field(default_factory=list)


class BillReportRow(BaseModel):
    """Shop-month breakdown row inside an overview report."""

    id: str
    sno: Optional[int] = None
    shop_id: str
    shop_name: str
    shop_numbers: list[str] = Field(default_factory=list)
    billing_month: str
    monthly_sales: float = 0.0
    rs_licensing_fee: float = 0.0
    gst_licensing_fee: float = 0.0
    gst_18_percent: float = 0.0
    cash_amount: float = 0.0
    maintenance: Optional[float] = None
    maintenance_missing_alert: bool = False
    eb_units: float = 0.0
    eb_charges: float = 0.0
    monthly_total: float = 0.0
    previous_outstandings: float = 0.0
    total_paid: float = 0.0
    total_balance: float = 0.0


class BillReportResponse(BaseModel):
    """Aggregated monthly, yearly, or range overview report."""

    mode: str
    period_label: str
    has_data: bool
    bill_count: int = 0
    total_sales: float = 0.0
    total_rs_fee: float = 0.0
    total_gst: float = 0.0
    total_gst_licensing_fee: float = 0.0
    total_maintenance: float = 0.0
    total_eb_charges: float = 0.0
    total_billed: float = 0.0
    total_paid: float = 0.0
    total_pending_balance: float = 0.0
    rows: list[BillReportRow] = Field(default_factory=list)


class SendBillEmailsRequest(BaseModel):
    """Payload to send monthly billing statement emails to selected shops."""

    billing_month: str = Field(..., min_length=7, max_length=7)
    shop_ids: list[str] = Field(..., min_length=1)
    template_type: Literal["gst", "invoice", "warning"] = "gst"


class SendBillEmailsResponse(BaseModel):
    """Summary returned after sending monthly billing statement emails."""

    ok: bool = True
    queued: bool = True
    message: str = ""
    template_type: str = "gst"
    sent_count: int = 0
    sent_to: list[str] = Field(default_factory=list)
    skipped_shops: list[str] = Field(default_factory=list)
    failed_shops: list[str] = Field(default_factory=list)

