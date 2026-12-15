from datetime import date, datetime
from typing import Any, Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from ..utils.parsers import normalize_percentage


class ShopCreate(BaseModel):
    """Payload for manually creating a shop."""

    sno: Optional[int] = Field(default=None, ge=1)
    shop_name: str = Field(..., min_length=1)
    shop_numbers_raw: str = Field(..., min_length=1)
    agreement_date: Optional[date] = None
    gst_number: Optional[str] = None
    owner_name: Optional[str] = None
    owner_id_proof: Optional[str] = None
    address: Optional[str] = None
    contact_number: Optional[str] = None
    email_id: Optional[str] = None
    menu_highlights: Optional[str] = None
    shop_size: Optional[str] = None
    advance_amount: float = Field(default=0.0, ge=0.0)
    fixed_rs_licensing_fee: float = Field(
        default=0.0,
        ge=0.0,
        validation_alias=AliasChoices(
            "fixed_rs_licensing_fee",
            "default_mg_licensing_fee",
        ),
    )
    revenue_share_percent: float = Field(default=0.0, ge=0.0)
    default_gst_licensing_fee: float = Field(default=0.0, ge=0.0)
    default_maintenance: Optional[float] = Field(default=None, ge=0.0)
    aliases: list[str] = Field(default_factory=list)

    @field_validator("revenue_share_percent", mode="before")
    @classmethod
    def _normalize_rev_share(cls, value: object) -> float:
        return normalize_percentage(value, default=0.0)


class ShopUpdate(BaseModel):
    """Payload for partially updating a shop."""

    sno: Optional[int] = Field(default=None, ge=1)
    shop_name: Optional[str] = Field(default=None, min_length=1)
    shop_numbers_raw: Optional[str] = Field(default=None, min_length=1)
    agreement_date: Optional[date] = None
    gst_number: Optional[str] = None
    owner_name: Optional[str] = None
    owner_id_proof: Optional[str] = None
    address: Optional[str] = None
    contact_number: Optional[str] = None
    email_id: Optional[str] = None
    menu_highlights: Optional[str] = None
    shop_size: Optional[str] = None
    advance_amount: Optional[float] = Field(default=None, ge=0.0)
    fixed_rs_licensing_fee: Optional[float] = Field(
        default=None,
        ge=0.0,
        validation_alias=AliasChoices(
            "fixed_rs_licensing_fee",
            "default_mg_licensing_fee",
        ),
    )
    revenue_share_percent: Optional[float] = Field(default=None, ge=0.0)
    default_gst_licensing_fee: Optional[float] = Field(default=None, ge=0.0)
    default_maintenance: Optional[float] = Field(default=None, ge=0.0)
    aliases: Optional[list[str]] = None

    @field_validator("revenue_share_percent", mode="before")
    @classmethod
    def _normalize_rev_share(cls, value: object) -> Optional[float]:
        if value is None:
            return None
        return normalize_percentage(value, default=0.0)


class ShopResponse(BaseModel):
    """Serialized shop master record."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    sno: Optional[int] = None
    shop_name: str
    aliases: list[str] = Field(default_factory=list)
    shop_numbers_raw: str
    shop_numbers: list[str] = Field(default_factory=list)
    agreement_date: Optional[str] = None
    agreement_expiry_date: Optional[str] = None
    agreement_status: Literal["Active", "Vacated"]
    gst_number: Optional[str] = None
    owner_name: Optional[str] = None
    owner_id_proof: Optional[str] = None
    address: Optional[str] = None
    contact_number: Optional[str] = None
    email_id: Optional[str] = None
    exceeds_50_percent_advance: bool = False
    advance_50_threshold: float = 0.0
    advance_50_alert_sent: bool = False
    menu_highlights: Optional[str] = None
    shop_size: Optional[str] = None
    advance_amount: float = 0.0
    fixed_rs_licensing_fee: float = 0.0
    revenue_share_percent: float = 0.0
    default_gst_licensing_fee: float = 0.0
    default_maintenance: Optional[float] = None
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    last_updated_fields: list[str] = Field(default_factory=list)
    last_updated_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ShopBulkDeleteRequest(BaseModel):
    """Payload for bulk deleting shops with cascading cleanup."""

    shop_ids: list[str] = Field(..., min_length=1)


class ShopDeleteResponse(BaseModel):
    """Summary returned after deleting one or more shops and cascading dependents."""

    status: str = "deleted"
    id: Optional[str] = None
    deleted_count: int = 0
    deleted_eb: int = 0
    deleted_shops: int = 0
    deleted_eb_records: int = 0
    deleted_bills: int = 0
    deleted_revisions: int = 0

