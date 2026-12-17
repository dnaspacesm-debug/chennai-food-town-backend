from pydantic import BaseModel, Field


class ExcelUploadResponse(BaseModel):
    """Summary returned after parsing and importing an Excel workbook."""

    status: str = "success"
    billing_month: str
    shops_upserted: int
    created_count: int = 0
    updated_count: int = 0
    skipped_count: int = 0
    eb_records_upserted: int
    bills_upserted: int
    total_uploads: int = 0
    warnings: list[str] = Field(default_factory=list)
    alerts: list[str] = Field(default_factory=list)


class UploadHistoryItem(BaseModel):
    """Single persisted Excel upload history entry."""

    id: str
    filename: str
    uploaded_at: str
    billing_month: str
    shops_upserted: int
    created_count: int = 0
    updated_count: int = 0
    skipped_count: int = 0
    eb_records_upserted: int
    bills_upserted: int


class UploadHistoryResponse(BaseModel):
    """Persisted upload counter and chronological upload history."""

    total_uploads: int
    uploads: list[UploadHistoryItem] = Field(default_factory=list)


class ExtraExcelUploadResponse(BaseModel):
    """Summary returned after merging extra shop details and/or monthly sales."""

    status: str = "success"
    billing_month: str = ""
    detected_months: list[str] = Field(default_factory=list)
    shops_updated: int = 0
    sales_bills_updated: int = 0
    total_uploads: int = 0
    detected_mappings: list[str] = Field(default_factory=list)
    updated_details: list[str] = Field(default_factory=list)
    unmatched_shops: list[str] = Field(default_factory=list)
    alerts: list[str] = Field(default_factory=list)
