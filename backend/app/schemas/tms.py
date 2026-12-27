from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class TmsCustomer(BaseModel):
    name: str
    phone: str
    preferred_language: str | None = None


class TmsAddress(BaseModel):
    line1: str = ""
    landmark: str | None = None
    city: str = ""
    pincode: str = ""


class TmsItem(BaseModel):
    sku: str
    name: str
    qty: int = 1


class TmsNdrEvent(BaseModel):
    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    courier_remark: str = ""
    attempt_no: int = 1
    attempted_at: datetime
    payment_mode: str = "COD"
    cod_amount: int = 0
    customer: TmsCustomer
    address: TmsAddress
    items: list[TmsItem] = Field(default_factory=list)
    status: str = "open"


class TmsNdrPage(BaseModel):
    data: list[TmsNdrEvent]
    page: int
    per_page: int
    total: int
    next_page: int | None = None


class TmsNextAttempt(BaseModel):
    date: str
    slot: str


class TmsTimelineEntry(BaseModel):
    at: str
    event: str
    detail: str | None = None


class TmsShipment(BaseModel):
    awb: str
    brand: str | None = None
    status: str
    payment_mode: str = "COD"
    cod_amount: int | None = None
    address: TmsAddress
    next_attempt: TmsNextAttempt | None = None
    payment_link: str | None = None
    opted_out: bool = False
    timeline: list[TmsTimelineEntry] = Field(default_factory=list)


class TmsPincodeResult(BaseModel):
    pincode: str
    valid: bool
    serviceable: bool


class TmsTenantCreated(BaseModel):
    tenant_id: str
    api_key: str
    ndr_events: int
    extra: dict[str, Any] = Field(default_factory=dict)
