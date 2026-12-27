"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, Clock, CheckCircle2, AlertTriangle, MessageSquare } from "lucide-react";
import { fetchShipmentDetail, fetchShipmentTimeline } from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

const CATEGORY_DOT: Record<string, string> = {
  ndr: "bg-amber-500",
  chat: "bg-sky-600",
  system: "bg-slate-500",
  tms: "bg-teal-600",
  operator: "bg-indigo-600",
};

export default function ShipmentTimelinePage() {
  const params = useParams<{ awb: string }>();
  const awb = decodeURIComponent(params.awb);

  const detailQuery = useQuery({
    queryKey: ["ops-shipment-detail", awb],
    queryFn: () => fetchShipmentDetail(awb),
  });

  const timelineQuery = useQuery({
    queryKey: ["ops-shipment-timeline", awb],
    queryFn: () => fetchShipmentTimeline(awb),
    refetchInterval: 8000,
  });

  if (detailQuery.isLoading) {
    return <div className="text-xs text-slate-500">Loading shipment timeline...</div>;
  }

  if (detailQuery.isError || !detailQuery.data) {
    return (
      <div className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-xs text-rose-800 flex items-center gap-2">
        <AlertTriangle className="h-4 w-4" />
        <span>Shipment not found or failed to load.</span>
      </div>
    );
  }

  const shp = detailQuery.data;
  const entries = timelineQuery.data?.entries ?? [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Link
            href="/shipments"
            className="rounded-md border border-slate-200 bg-white p-1.5 text-slate-600 hover:bg-slate-50"
          >
            <ArrowLeft className="h-4 w-4" />
          </Link>
          <div>
            <div className="flex items-center gap-2.5">
              <h1 className="text-xl font-semibold font-mono text-slate-900">
                {shp.awb}
              </h1>
              <StatusBadge value={shp.tms_status} />
              {shp.opted_out && <StatusBadge value="OPTED_OUT" />}
            </div>
            <p className="text-xs text-slate-500 mt-0.5">
              {shp.brand} &middot; Customer {shp.customer_identifier} &middot;{" "}
              {shp.address_city} ({shp.address_pincode})
            </p>
          </div>
        </div>

        {shp.conversation_id && (
          <Link
            href={`/conversations/${shp.conversation_id}`}
            className="inline-flex items-center gap-1.5 rounded-md bg-[#0B1F3A] px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
          >
            <MessageSquare className="h-3.5 w-3.5" />
            Manage Conversation
          </Link>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        {/* Chronological Timeline */}
        <div className="lg:col-span-2 rounded-lg border border-slate-200 bg-white p-5">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold text-slate-900">
              Complete Chronological Event Timeline
            </h2>
            <span className="text-[11px] text-slate-500 tabular-nums">
              {entries.length} persisted events
            </span>
          </div>

          {entries.length === 0 ? (
            <p className="text-xs text-slate-500">No events recorded yet.</p>
          ) : (
            <ol className="relative border-l border-slate-200 ml-2.5 space-y-5">
              {entries.map((entry, idx) => (
                <li key={`${entry.event_key}-${idx}`} className="ml-5">
                  <span
                    className={`absolute -left-1.5 mt-1.5 h-3 w-3 rounded-full ring-4 ring-white ${
                      CATEGORY_DOT[entry.category] ?? "bg-slate-400"
                    }`}
                  />
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-900">
                      {entry.title}
                    </span>
                    <span className="inline-flex items-center gap-1 text-[11px] text-slate-500 tabular-nums">
                      <Clock className="h-3 w-3" />
                      {new Date(entry.timestamp).toLocaleString()}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-slate-700 whitespace-pre-wrap">
                    {entry.detail}
                  </p>
                  <div className="mt-1 text-[11px] text-slate-400">
                    Actor: {entry.actor} &middot; Event: {entry.event_key}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </div>

        {/* Shipment & Outbox Sidebar */}
        <div className="space-y-4">
          <div className="rounded-lg border border-slate-200 bg-white p-4 space-y-2.5 text-xs">
            <h3 className="text-sm font-semibold text-slate-900">
              Shipment Snapshot
            </h3>
            <div className="flex justify-between">
              <span className="text-slate-500">Payment Mode</span>
              <span className="font-medium text-slate-900">
                {shp.payment_mode} (₹{shp.cod_amount})
              </span>
            </div>
            <div>
              <span className="text-slate-500 block">Delivery Address</span>
              <span className="text-slate-800">
                {shp.address_line1}
                {shp.address_landmark ? `, near ${shp.address_landmark}` : ""},{" "}
                {shp.address_city} - {shp.address_pincode}
              </span>
            </div>
            {shp.next_attempt_date && (
              <div className="flex justify-between">
                <span className="text-slate-500">Next Attempt</span>
                <span className="font-medium text-emerald-700">
                  {shp.next_attempt_date} ({shp.next_attempt_slot})
                </span>
              </div>
            )}
            {shp.payment_link && (
              <div>
                <span className="text-slate-500 block">Payment Link</span>
                <span className="text-teal-700 break-all">{shp.payment_link}</span>
              </div>
            )}
          </div>

          <div className="rounded-lg border border-slate-200 bg-white p-4 space-y-3 text-xs">
            <h3 className="text-sm font-semibold text-slate-900">
              TMS Write Outbox
            </h3>
            {shp.outbox_history.length === 0 ? (
              <p className="text-slate-500">No TMS write-backs executed yet.</p>
            ) : (
              shp.outbox_history.map((ob) => (
                <div
                  key={ob.id}
                  className="rounded border border-slate-200 p-2.5 space-y-1"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-slate-900 uppercase">
                      {ob.action_type}
                    </span>
                    <StatusBadge value={ob.status} />
                  </div>
                  <div className="text-[11px] text-slate-500 font-mono truncate">
                    Key: {ob.idempotency_key}
                  </div>
                  <div className="text-[11px] text-slate-500 flex items-center gap-1">
                    <CheckCircle2 className="h-3 w-3 text-teal-600" />
                    Attempts: {ob.attempts}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
