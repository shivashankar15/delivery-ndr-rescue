import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class DistributionItem(BaseModel):
    label: str
    count: int


class DailyTrendPoint(BaseModel):
    date: str
    total_ndr: int
    rescued: int
    rto_confirmed: int


class ActivityItem(BaseModel):
    id: str
    entity_type: str
    entity_id: str
    event_type: str
    actor: str
    created_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class OpsMetricsResponse(BaseModel):
    # Actual measured counts (unique shipments)
    total_ndr_shipments: int
    customers_contacted: int
    conversations_in_progress: int
    successfully_resolved: int
    rescued_shipments: int
    rescued_percentage: float
    rto_confirmed: int
    pending_human_intervention: int
    average_resolution_time_minutes: float | None

    # Estimates (explicitly flagged)
    estimated_rto_cost_per_shipment_inr: float
    estimated_rto_cost_avoided_inr: float
    estimated_rto_savings_is_estimate: bool = True
    ai_cost_total_inr: float
    ai_cost_per_rescued_shipment_inr: float

    # Breakdowns
    ndr_reason_distribution: list[DistributionItem]
    resolution_outcome_distribution: list[DistributionItem]
    daily_rescue_trend: list[DailyTrendPoint]
    language_distribution: list[DistributionItem]
    recent_activity: list[ActivityItem]


class ShipmentQueueItem(BaseModel):
    awb: str
    brand: str
    customer_identifier: str
    city: str
    pincode: str
    reason_code: str
    courier_remark: str
    attempt_no: int
    payment_mode: str
    cod_amount: int
    tms_status: str
    opted_out: bool
    conversation_id: uuid.UUID | None
    conversation_state: str | None
    detected_language: str | None
    ownership: Literal["AI", "HUMAN", "UNASSIGNED"]
    assigned_operator: str | None
    resolution_action: str | None
    last_activity_at: datetime


class PaginatedShipmentsResponse(BaseModel):
    items: list[ShipmentQueueItem]
    total: int
    page: int
    per_page: int
    total_pages: int
    available_brands: list[str]
    available_cities: list[str]


class OutboxSummary(BaseModel):
    id: uuid.UUID
    action_type: str
    idempotency_key: str
    status: str
    attempts: int
    last_http_status: int | None
    last_error: str | None
    payload: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class ShipmentDetailResponse(BaseModel):
    awb: str
    brand: str
    customer_identifier: str
    payment_mode: str
    cod_amount: int
    tms_status: str
    opted_out: bool
    address_line1: str
    address_landmark: str | None
    address_city: str
    address_pincode: str
    next_attempt_date: str | None
    next_attempt_slot: str | None
    payment_link: str | None
    items: list[dict[str, Any]]
    latest_ndr: dict[str, Any] | None
    conversation_id: uuid.UUID | None
    conversation_state: str | None
    outbox_history: list[OutboxSummary]


class TimelineEntry(BaseModel):
    timestamp: datetime
    event_key: str
    title: str
    category: Literal["ndr", "chat", "system", "tms", "operator"]
    actor: str
    detail: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class ShipmentTimelineResponse(BaseModel):
    awb: str
    entries: list[TimelineEntry]


class MessageResponse(BaseModel):
    id: uuid.UUID
    sender: str
    content: str
    language: str | None
    turn_index: int
    created_at: datetime


class ConversationSummary(BaseModel):
    id: uuid.UUID
    ndr_id: str
    awb: str
    brand: str
    city: str
    reason_code: str
    state: str
    detected_language: str
    human_takeover: bool
    assigned_operator: str | None
    takeover_at: datetime | None
    released_at: datetime | None
    reminder_sent: bool
    resolution_action: str | None
    turn_count: int
    updated_at: datetime


class PaginatedConversationsResponse(BaseModel):
    items: list[ConversationSummary]
    total: int
    page: int
    per_page: int


class ConversationDetailResponse(BaseModel):
    id: uuid.UUID
    ndr_id: str
    awb: str
    state: str
    detected_language: str
    human_takeover: bool
    assigned_operator: str | None
    takeover_at: datetime | None
    released_at: datetime | None
    reminder_sent: bool
    reminder_sent_at: datetime | None
    draft_action: dict[str, Any] | None
    resolution_action: str | None
    turn_count: int
    estimated_cost_inr: float
    first_outreach_at: datetime | None
    resolved_at: datetime | None
    shipment: ShipmentDetailResponse
    messages: list[MessageResponse]
    outbox_history: list[OutboxSummary]


class TakeoverRequest(BaseModel):
    operator_id: str = Field(min_length=1, max_length=128)


class ReleaseRequest(BaseModel):
    operator_id: str = Field(min_length=1, max_length=128)


class OperatorMessageRequest(BaseModel):
    operator_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=4000)


class BrandConfigResponse(BaseModel):
    brand_name: str
    tone: str
    supported_languages: list[str]
    allowed_actions: list[str]
    reminder_enabled: bool
    reminder_after_seconds: int | None
    mandatory_safety_policies: list[str]


class BrandConfigUpdateRequest(BaseModel):
    tone: Literal["empathetic_concise", "formal", "friendly"] = "empathetic_concise"
    supported_languages: list[Literal["en", "hi", "hinglish", "ta", "kn"]] = Field(
        default_factory=lambda: ["en", "hi", "hinglish", "ta", "kn"], min_length=1
    )
    allowed_actions: list[Literal["reattempt", "address_update", "payment-mode", "rto"]] = Field(
        default_factory=lambda: ["reattempt", "address_update", "payment-mode", "rto"], min_length=1
    )
    reminder_enabled: bool = True
    reminder_after_seconds: int | None = Field(default=None, ge=10, le=86400)


class ChatStartRequest(BaseModel):
    awb: str = Field(min_length=1, max_length=64)
    tms_api_key: str | None = None


class ChatStartResponse(BaseModel):
    conversation_id: uuid.UUID
    awb: str
    brand: str
    reason_code: str
    state: str
    detected_language: str
    human_takeover: bool
    messages: list[MessageResponse]


class ChatTurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ChatTurnResponse(BaseModel):
    state: str
    detected_language: str
    human_takeover: bool
    replies: list[MessageResponse]
