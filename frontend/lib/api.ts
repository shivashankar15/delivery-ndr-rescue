import type {
  BrandConfig,
  ChatStartResponse,
  ChatTurnResponse,
  ConversationDetail,
  OpsMetrics,
  PaginatedConversations,
  PaginatedShipments,
  ShipmentDetail,
  ShipmentTimeline,
} from "@/types";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
const OPS_API_KEY = process.env.NEXT_PUBLIC_OPS_API_KEY;

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(OPS_API_KEY ? { "X-Ops-Key": OPS_API_KEY } : {}),
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (body?.detail) detail = String(body.detail);
    } catch {
      // keep status message
    }
    throw new Error(detail);
  }
  return res.json();
}

export function fetchMetrics(): Promise<OpsMetrics> {
  return apiRequest<OpsMetrics>("/api/ops/metrics");
}

export interface ShipmentFilterParams {
  search_awb?: string;
  reason_code?: string;
  state?: string;
  brand?: string;
  language?: string;
  city?: string;
  payment_mode?: string;
  ownership?: string;
  date_from?: string;
  date_to?: string;
  sort_by?: string;
  sort_dir?: "asc" | "desc";
  page?: number;
  per_page?: number;
}

export function fetchShipments(
  params: ShipmentFilterParams
): Promise<PaginatedShipments> {
  const query = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") {
      query.set(k, String(v));
    }
  });
  return apiRequest<PaginatedShipments>(`/api/ops/shipments?${query.toString()}`);
}

export function fetchShipmentDetail(awb: string): Promise<ShipmentDetail> {
  return apiRequest<ShipmentDetail>(`/api/ops/shipments/${encodeURIComponent(awb)}`);
}

export function fetchShipmentTimeline(awb: string): Promise<ShipmentTimeline> {
  return apiRequest<ShipmentTimeline>(
    `/api/ops/shipments/${encodeURIComponent(awb)}/timeline`
  );
}

export function fetchConversations(params?: {
  state?: string;
  human_takeover?: boolean;
  page?: number;
  per_page?: number;
}): Promise<PaginatedConversations> {
  const query = new URLSearchParams();
  if (params?.state) query.set("state", params.state);
  if (params?.human_takeover !== undefined)
    query.set("human_takeover", String(params.human_takeover));
  if (params?.page) query.set("page", String(params.page));
  if (params?.per_page) query.set("per_page", String(params.per_page));
  return apiRequest<PaginatedConversations>(`/api/ops/conversations?${query.toString()}`);
}

export function fetchConversationDetail(id: string): Promise<ConversationDetail> {
  return apiRequest<ConversationDetail>(`/api/ops/conversations/${encodeURIComponent(id)}`);
}

export function takeoverConversation(
  id: string,
  operator_id: string
): Promise<ConversationDetail> {
  return apiRequest<ConversationDetail>(
    `/api/ops/conversations/${encodeURIComponent(id)}/takeover`,
    { method: "POST", body: JSON.stringify({ operator_id }) }
  );
}

export function releaseConversation(
  id: string,
  operator_id: string
): Promise<ConversationDetail> {
  return apiRequest<ConversationDetail>(
    `/api/ops/conversations/${encodeURIComponent(id)}/release`,
    { method: "POST", body: JSON.stringify({ operator_id }) }
  );
}

export function sendOperatorMessage(
  id: string,
  operator_id: string,
  text: string
): Promise<ConversationDetail> {
  return apiRequest<ConversationDetail>(
    `/api/ops/conversations/${encodeURIComponent(id)}/messages`,
    { method: "POST", body: JSON.stringify({ operator_id, text }) }
  );
}

export function fetchBrands(): Promise<BrandConfig[]> {
  return apiRequest<BrandConfig[]>("/api/ops/brands");
}

export function updateBrandConfig(
  brandName: string,
  payload: Omit<BrandConfig, "brand_name" | "mandatory_safety_policies">
): Promise<BrandConfig> {
  return apiRequest<BrandConfig>(
    `/api/ops/brands/${encodeURIComponent(brandName)}`,
    { method: "PUT", body: JSON.stringify(payload) }
  );
}

export function startCustomerChat(
  awb: string,
  tms_api_key?: string
): Promise<ChatStartResponse> {
  return apiRequest<ChatStartResponse>("/api/chat/start", {
    method: "POST",
    body: JSON.stringify({ awb, tms_api_key: tms_api_key || undefined }),
  });
}

export function fetchCustomerChatSession(
  conversationId: string
): Promise<ChatStartResponse> {
  return apiRequest<ChatStartResponse>(
    `/api/chat/${encodeURIComponent(conversationId)}`
  );
}

export function sendCustomerChatMessage(
  conversationId: string,
  text: string
): Promise<ChatTurnResponse> {
  return apiRequest<ChatTurnResponse>(
    `/api/chat/${encodeURIComponent(conversationId)}/messages`,
    { method: "POST", body: JSON.stringify({ text }) }
  );
}
