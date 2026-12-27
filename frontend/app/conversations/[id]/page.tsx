"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import {
  ArrowLeft,
  Bot,
  Send,
  ShieldAlert,
  UserCheck,
  RefreshCw,
  Clock,
} from "lucide-react";
import {
  fetchConversationDetail,
  releaseConversation,
  sendOperatorMessage,
  takeoverConversation,
} from "@/lib/api";
import { LanguageBadge, StatusBadge } from "@/components/StatusBadge";

export default function ConversationWorkspacePage() {
  const params = useParams<{ id: string }>();
  const convId = params.id;
  const queryClient = useQueryClient();

  const [operatorId, setOperatorId] = useState("fatima@dellivery.in");
  const [replyText, setReplyText] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);

  const query = useQuery({
    queryKey: ["ops-conversation-detail", convId],
    queryFn: () => fetchConversationDetail(convId),
    refetchInterval: 4000,
  });

  const takeoverMut = useMutation({
    mutationFn: () => takeoverConversation(convId, operatorId.trim() || "ops-desk"),
    onSuccess: (updated) => {
      setActionError(null);
      queryClient.setQueryData(["ops-conversation-detail", convId], updated);
    },
    onError: (err) => setActionError(err instanceof Error ? err.message : "Takeover failed"),
  });

  const releaseMut = useMutation({
    mutationFn: () => releaseConversation(convId, operatorId.trim() || "ops-desk"),
    onSuccess: (updated) => {
      setActionError(null);
      queryClient.setQueryData(["ops-conversation-detail", convId], updated);
    },
    onError: (err) => setActionError(err instanceof Error ? err.message : "Release failed"),
  });

  const sendMut = useMutation({
    mutationFn: (text: string) =>
      sendOperatorMessage(convId, operatorId.trim() || "ops-desk", text),
    onSuccess: (updated) => {
      setActionError(null);
      setReplyText("");
      queryClient.setQueryData(["ops-conversation-detail", convId], updated);
    },
    onError: (err) => setActionError(err instanceof Error ? err.message : "Send failed"),
  });

  if (query.isLoading) {
    return <div className="text-xs text-slate-500">Loading conversation workspace...</div>;
  }

  if (query.isError || !query.data) {
    return (
      <div className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-xs text-rose-800">
        Failed to load conversation.
      </div>
    );
  }

  const conv = query.data;
  const shp = conv.shipment;
  const isOptedOut = conv.state === "OPTED_OUT" || shp.opted_out;

  function handleSend(e: React.FormEvent) {
    e.preventDefault();
    if (!replyText.trim() || isOptedOut) return;
    sendMut.mutate(replyText.trim());
  }

  return (
    <div className="space-y-4">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Link
            href="/conversations"
            className="rounded-md border border-slate-200 bg-white p-1.5 text-slate-600 hover:bg-slate-50"
          >
            <ArrowLeft className="h-4 w-4" />
          </Link>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-lg font-semibold font-mono text-slate-900">
                {conv.awb}
              </h1>
              <StatusBadge value={conv.state} />
              <LanguageBadge lang={conv.detected_language} />
              {conv.human_takeover ? (
                <span className="inline-flex items-center gap-1 rounded-md bg-indigo-50 border border-indigo-200 px-2 py-0.5 text-[11px] font-medium text-indigo-700">
                  <UserCheck className="h-3 w-3" />
                  Human Takeover ({conv.assigned_operator})
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 rounded-md bg-teal-50 border border-teal-200 px-2 py-0.5 text-[11px] font-medium text-teal-700">
                  <Bot className="h-3 w-3" />
                  AI Autonomous
                </span>
              )}
            </div>
            <p className="text-xs text-slate-500 mt-0.5">
              {shp.brand} &middot; Customer {shp.customer_identifier} &middot; NDR:{" "}
              {shp.latest_ndr?.reason_code ?? "N/A"}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <Link
            href={`/shipments/${encodeURIComponent(conv.awb)}`}
            className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            Full Timeline
          </Link>
          <button
            type="button"
            onClick={() => query.refetch()}
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${query.isFetching ? "animate-spin" : ""}`} />
            Sync
          </button>
        </div>
      </div>

      {actionError && (
        <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
          {actionError}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        {/* Conversation Thread & Operator Controls */}
        <div className="lg:col-span-2 flex flex-col rounded-lg border border-slate-200 bg-white overflow-hidden">
          {/* Intervention Control Bar */}
          <div className="border-b border-slate-200 bg-slate-50 px-4 py-3 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <label className="text-[11px] font-medium text-slate-600">
                Operator:
              </label>
              <input
                type="text"
                value={operatorId}
                onChange={(e) => setOperatorId(e.target.value)}
                className="rounded border border-slate-200 bg-white px-2.5 py-1 text-xs w-44"
              />
            </div>

            <div className="flex items-center gap-2">
              {!conv.human_takeover ? (
                <button
                  type="button"
                  disabled={isOptedOut || takeoverMut.isPending}
                  onClick={() => takeoverMut.mutate()}
                  className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-40"
                >
                  <UserCheck className="h-3.5 w-3.5" />
                  Take Over Conversation
                </button>
              ) : (
                <button
                  type="button"
                  disabled={releaseMut.isPending}
                  onClick={() => releaseMut.mutate()}
                  className="inline-flex items-center gap-1.5 rounded-md border border-teal-600 bg-white px-3 py-1.5 text-xs font-medium text-teal-700 hover:bg-teal-50 disabled:opacity-40"
                >
                  <Bot className="h-3.5 w-3.5" />
                  Release Back to AI
                </button>
              )}
            </div>
          </div>

          {/* Messages */}
          <div className="flex-1 p-4 space-y-3 max-h-[520px] overflow-y-auto bg-slate-50/40">
            {conv.messages.map((m) => {
              if (m.sender === "SYSTEM") {
                return (
                  <div key={m.id} className="flex justify-center">
                    <div className="rounded-full bg-slate-200/80 px-3 py-1 text-[11px] text-slate-700">
                      {m.content} &middot;{" "}
                      {new Date(m.created_at).toLocaleTimeString([], {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </div>
                  </div>
                );
              }
              const isCustomer = m.sender === "CUSTOMER";
              const isHuman = m.sender === "HUMAN";
              return (
                <div
                  key={m.id}
                  className={`flex ${isCustomer ? "justify-start" : "justify-end"}`}
                >
                  <div
                    className={`max-w-[78%] rounded-lg px-3.5 py-2.5 text-xs border ${
                      isCustomer
                        ? "bg-white border-slate-200 text-slate-900"
                        : isHuman
                        ? "bg-indigo-600 border-indigo-600 text-white"
                        : "bg-[#0B1F3A] border-[#0B1F3A] text-slate-100"
                    }`}
                  >
                    <div
                      className={`flex items-center justify-between gap-3 text-[10px] mb-1 ${
                        isCustomer ? "text-slate-500" : "text-slate-300"
                      }`}
                    >
                      <span className="font-semibold uppercase tracking-wider">
                        {isCustomer
                          ? "Customer"
                          : isHuman
                          ? `Operator (${conv.assigned_operator ?? "Ops"})`
                          : "AI Agent"}
                      </span>
                      <span className="tabular-nums">
                        {new Date(m.created_at).toLocaleTimeString([], {
                          hour: "2-digit",
                          minute: "2-digit",
                        })}
                      </span>
                    </div>
                    <p className="whitespace-pre-wrap leading-relaxed">{m.content}</p>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Operator Reply Input */}
          <form
            onSubmit={handleSend}
            className="border-t border-slate-200 bg-white p-3 flex items-center gap-2"
          >
            {isOptedOut ? (
              <div className="flex items-center gap-2 text-xs text-rose-700 font-medium py-1">
                <ShieldAlert className="h-4 w-4" />
                Customer sent STOP — outbound messaging is permanently disabled.
              </div>
            ) : (
              <>
                <input
                  type="text"
                  placeholder={
                    conv.human_takeover
                      ? "Send operator message to customer (AI paused)..."
                      : "Send operator message (auto-activates Human Takeover)..."
                  }
                  value={replyText}
                  onChange={(e) => setReplyText(e.target.value)}
                  className="flex-1 rounded-md border border-slate-200 px-3 py-2 text-xs focus:border-indigo-600 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={!replyText.trim() || sendMut.isPending}
                  className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-40"
                >
                  <Send className="h-3.5 w-3.5" />
                  Send
                </button>
              </>
            )}
          </form>
        </div>

        {/* Right Details Panel */}
        <div className="space-y-4 text-xs">
          <div className="rounded-lg border border-slate-200 bg-white p-4 space-y-2.5">
            <h2 className="text-sm font-semibold text-slate-900">
              NDR &amp; Shipment Details
            </h2>
            <div className="flex justify-between">
              <span className="text-slate-500">NDR Reason</span>
              <span className="font-medium text-slate-900">
                {shp.latest_ndr?.reason_code ?? "N/A"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Courier Remark</span>
              <span className="text-slate-700 text-right max-w-[180px]">
                {shp.latest_ndr?.courier_remark ?? "—"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Payment Mode</span>
              <span className="font-medium text-slate-900">
                {shp.payment_mode} (₹{shp.cod_amount})
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">AI Cost</span>
              <span className="tabular-nums text-slate-800">
                ₹{conv.estimated_cost_inr.toFixed(4)}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Delivery Outcome</span>
              <span className="font-medium text-teal-700">
                {conv.resolution_action ?? shp.tms_status}
              </span>
            </div>
            {conv.takeover_at && (
              <div className="flex justify-between text-[11px]">
                <span className="text-slate-500">Takeover At</span>
                <span className="tabular-nums text-slate-700">
                  {new Date(conv.takeover_at).toLocaleString()}
                </span>
              </div>
            )}
            {conv.released_at && (
              <div className="flex justify-between text-[11px]">
                <span className="text-slate-500">Released At</span>
                <span className="tabular-nums text-slate-700">
                  {new Date(conv.released_at).toLocaleString()}
                </span>
              </div>
            )}
          </div>

          <div className="rounded-lg border border-slate-200 bg-white p-4 space-y-2">
            <h3 className="text-sm font-semibold text-slate-900">
              Collected Structured Data
            </h3>
            {conv.draft_action ? (
              <pre className="rounded bg-slate-50 border border-slate-200 p-2.5 text-[11px] text-slate-800 overflow-x-auto">
                {JSON.stringify(conv.draft_action, null, 2)}
              </pre>
            ) : (
              <p className="text-slate-500">No structured slots collected yet.</p>
            )}
          </div>

          <div className="rounded-lg border border-slate-200 bg-white p-4 space-y-2.5">
            <h3 className="text-sm font-semibold text-slate-900">
              TMS Action History
            </h3>
            {conv.outbox_history.length === 0 ? (
              <p className="text-slate-500">No TMS write-backs triggered yet.</p>
            ) : (
              conv.outbox_history.map((ob) => (
                <div
                  key={ob.id}
                  className="rounded border border-slate-200 p-2.5 space-y-1"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold uppercase text-slate-800">
                      {ob.action_type}
                    </span>
                    <StatusBadge value={ob.status} />
                  </div>
                  <div className="flex items-center gap-1 text-[11px] text-slate-500">
                    <Clock className="h-3 w-3" />
                    {new Date(ob.updated_at).toLocaleTimeString()} &middot; Attempts:{" "}
                    {ob.attempts}
                  </div>
                  {ob.last_error && (
                    <div className="text-[11px] text-rose-700">{ob.last_error}</div>
                  )}
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
