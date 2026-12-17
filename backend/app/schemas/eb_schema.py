from datetime import datetime
from typing import Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class MeterReadingInput(BaseModel):
    """Input reading for a main or sub electricity meter."""

    meter_id: Optional[str] = None
    meter_name: str = Field(..., min_length=1)
    meter_type: Literal["main", "sub"] = "main"
    previous_reading: Optional[float] = Field(default=None, ge=0.0)
    current_reading: float = Field(default=0.0, ge=0.0)
    unit_rate: Optional[float] = Field(default=None, gt=0.0)


class MeterResponse(BaseModel):
    """Calculated electricity meter breakdown."""

    meter_id: str
    meter_name: str
    meter_type: Literal["main", "sub"]
    previous_reading: float
    current_reading: float
    units: float
    unit_rate: float
    amount: float
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    days_count: Optional[int] = None


class DateWiseEBCreate(BaseModel):
    """Payload to save a date-range EB reading and auto-calculate units & charges."""

    shop_id: str = Field(..., min_length=1)
    meter_id: Optional[str] = None
    meter_name: Optional[str] = None
    month: str = Field(
        ...,
        min_length=6,
        validation_alias=AliasChoices("month", "billing_month"),
    )
    from_date: str = Field(..., min_length=10)
    to_date: str = Field(..., min_length=10)
    previous_reading: float = Field(..., ge=0.0)
    current_reading: float = Field(..., ge=0.0)
    unit_rate: float = Field(default=14.5, gt=0.0)


class EBReadingUpsert(BaseModel):
    """Payload to create or update monthly EB readings for a shop."""

    billing_month: str = Field(..., min_length=6)
    reading_date: Optional[str] = None
    unit_rate: float = Field(default=14.5, gt=0.0)
    meters: list[MeterReadingInput] = Field(..., min_length=1)


class SubMeterCreate(BaseModel):
    """Payload to dynamically add a sub-meter for a shop and billing month."""

    billing_month: str = Field(..., min_length=6)
    meter_name: str = Field(..., min_length=1)
    previous_reading: Optional[float] = Field(default=None, ge=0.0)
    current_reading: float = Field(default=0.0, ge=0.0)
    unit_rate: Optional[float] = Field(default=None, gt=0.0)


class SubMeterUpdate(BaseModel):
    """Payload to edit a specific meter's readings or unit rate."""

    billing_month: str = Field(..., min_length=6)
    meter_name: Optional[str] = Field(default=None, min_length=1)
    previous_reading: Optional[float] = Field(default=None, ge=0.0)
    current_reading: Optional[float] = Field(default=None, ge=0.0)
    unit_rate: Optional[float] = Field(default=None, gt=0.0)


class EBReadingResponse(BaseModel):
    """Serialized monthly electricity reading document."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    shop_id: str
    shop_name: str
    billing_month: str
    agreement_start_month: Optional[str] = None
    eb_active: bool = True
    note: Optional[str] = None
    reading_date: Optional[str] = None
    meters: list[MeterResponse] = Field(default_factory=list)
    total_units: float
    unit_rate: float
    total_eb_charges: float
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    days_count: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

