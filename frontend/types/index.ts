export type LanguageCode = "en" | "hi" | "hinglish" | "ta" | "kn";

export type ConversationState =
  | "INITIATED"
  | "AWAITING_CUSTOMER"
  | "COLLECTING_SLOT"
  | "COLLECTING_ADDRESS"
  | "COLLECTING_LANDMARK"
  | "COLLECTING_PAYMENT_CONFIRMATION"
  | "AWAITING_FINAL_CONFIRMATION"
  | "ACTION_PENDING"
  | "RESOLVED"
  | "HUMAN_HANDOFF"
  | "CLOSED"
  | "OPTED_OUT";

export interface DistributionItem {
  label: string;
  count: number;
}

export interface DailyTrendPoint {
  date: string;
  total_ndr: number;
  rescued: number;
  rto_confirmed: number;
}

export interface ActivityItem {
  id: string;
  entity_type: string;
  entity_id: string;
  event_type: string;
  actor: string;
  created_at: string;
  metadata: Record<string, unknown>;
}

export interface OpsMetrics {
  total_ndr_shipments: number;
  customers_contacted: number;
  conversations_in_progress: number;
  successfully_resolved: number;
  rescued_shipments: number;
  rescued_percentage: number;
  rto_confirmed: number;
  pending_human_intervention: number;
  average_resolution_time_minutes: number | null;
  estimated_rto_cost_per_shipment_inr: number;
  estimated_rto_cost_avoided_inr: number;
  estimated_rto_savings_is_estimate: boolean;
  ai_cost_total_inr: number;
  ai_cost_per_rescued_shipment_inr: number;
  ndr_reason_distribution: DistributionItem[];
  resolution_outcome_distribution: DistributionItem[];
  daily_rescue_trend: DailyTrendPoint[];
  language_distribution: DistributionItem[];
  recent_activity: ActivityItem[];
}

export interface ShipmentQueueItem {
  awb: string;
  brand: string;
  customer_identifier: string;
  city: string;
  pincode: string;
  reason_code: string;
  courier_remark: string;
  attempt_no: number;
  payment_mode: string;
  cod_amount: number;
  tms_status: string;
  opted_out: boolean;
  conversation_id: string | null;
  conversation_state: ConversationState | null;
  detected_language: LanguageCode | null;
  ownership: "AI" | "HUMAN" | "UNASSIGNED";
  assigned_operator: string | null;
  resolution_action: string | null;
  last_activity_at: string;
}

export interface PaginatedShipments {
  items: ShipmentQueueItem[];
  total: number;
  page: number;
  per_page: number;
  total_pages: number;
  available_brands: string[];
  available_cities: string[];
}

export interface OutboxSummary {
  id: string;
  action_type: string;
  idempotency_key: string;
  status: string;
  attempts: number;
  last_http_status: number | null;
  last_error: string | null;
  payload: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface ShipmentDetail {
  awb: string;
  brand: string;
  customer_identifier: string;
  payment_mode: string;
  cod_amount: number;
  tms_status: string;
  opted_out: boolean;
  address_line1: string;
  address_landmark: string | null;
  address_city: string;
  address_pincode: string;
  next_attempt_date: string | null;
  next_attempt_slot: string | null;
  payment_link: string | null;
  items: Array<{ sku: string; name: string; qty: number }>;
  latest_ndr: {
    ndr_id: string;
    reason_code: string;
    courier_remark: string;
    attempt_no: number;
    attempted_at: string;
    tms_ndr_status: string;
    preferred_language: string | null;
  } | null;
  conversation_id: string | null;
  conversation_state: ConversationState | null;
  outbox_history: OutboxSummary[];
}

export interface TimelineEntry {
  timestamp: string;
  event_key: string;
  title: string;
  category: "ndr" | "chat" | "system" | "tms" | "operator";
  actor: string;
  detail: string;
  metadata: Record<string, unknown>;
}

export interface ShipmentTimeline {
  awb: string;
  entries: TimelineEntry[];
}

export interface MessageItem {
  id: string;
  sender: "CUSTOMER" | "AI" | "HUMAN" | "SYSTEM";
  content: string;
  language: string | null;
  turn_index: number;
  created_at: string;
}

export interface ConversationSummary {
  id: string;
  ndr_id: string;
  awb: string;
  brand: string;
  city: string;
  reason_code: string;
  state: ConversationState;
  detected_language: LanguageCode;
  human_takeover: boolean;
  assigned_operator: string | null;
  takeover_at: string | null;
  released_at: string | null;
  reminder_sent: boolean;
  resolution_action: string | null;
  turn_count: number;
  updated_at: string;
}

export interface PaginatedConversations {
  items: ConversationSummary[];
  total: number;
  page: number;
  per_page: number;
}

export interface ConversationDetail {
  id: string;
  ndr_id: string;
  awb: string;
  state: ConversationState;
  detected_language: LanguageCode;
  human_takeover: boolean;
  assigned_operator: string | null;
  takeover_at: string | null;
  released_at: string | null;
  reminder_sent: boolean;
  reminder_sent_at: string | null;
  draft_action: Record<string, unknown> | null;
  resolution_action: string | null;
  turn_count: number;
  estimated_cost_inr: number;
  first_outreach_at: string | null;
  resolved_at: string | null;
  shipment: ShipmentDetail;
  messages: MessageItem[];
  outbox_history: OutboxSummary[];
}

export interface BrandConfig {
  brand_name: string;
  tone: "empathetic_concise" | "formal" | "friendly";
  supported_languages: LanguageCode[];
  allowed_actions: Array<"reattempt" | "address_update" | "payment-mode" | "rto">;
  reminder_enabled: boolean;
  reminder_after_seconds: number | null;
  mandatory_safety_policies: string[];
}

export interface ChatStartResponse {
  conversation_id: string;
  awb: string;
  brand: string;
  reason_code: string;
  state: ConversationState;
  detected_language: LanguageCode;
  human_takeover: boolean;
  messages: MessageItem[];
}

export interface ChatTurnResponse {
  state: ConversationState;
  detected_language: LanguageCode;
  human_takeover: boolean;
  replies: MessageItem[];
}
