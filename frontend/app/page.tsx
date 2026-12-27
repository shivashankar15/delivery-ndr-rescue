"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { RefreshCw, AlertTriangle, ArrowUpRight } from "lucide-react";
import { fetchMetrics } from "@/lib/api";
import type { DistributionItem } from "@/types";

function DistributionPanel({
  title,
  items,
  accentClass = "bg-teal-600",
}: {
  title: string;
  items: DistributionItem[];
  accentClass?: string;
}) {
  const total = items.reduce((acc, i) => acc + i.count, 0);
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-5">
      <h2 className="text-sm font-semibold text-slate-900">{title}</h2>
      {items.length === 0 ? (
        <p className="mt-4 text-xs text-slate-500">No recorded data yet.</p>
      ) : (
        <div className="mt-4 space-y-3">
          {items.map((item) => {
            const pct = total > 0 ? Math.round((item.count / total) * 100) : 0;
            return (
              <div key={item.label}>
                <div className="flex items-center justify-between text-xs mb-1">
                  <span className="font-medium text-slate-700">
                    {item.label.replace(/_/g, " ")}
                  </span>
                  <span className="tabular-nums text-slate-600">
                    {item.count} ({pct}%)
                  </span>
                </div>
                <div className="h-2 w-full rounded-full bg-slate-100 overflow-hidden">
                  <div
                    className={`h-full rounded-full ${accentClass}`}
                    style={{ width: `${pct}%` }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export default function OverviewPage() {
  const { data, isLoading, isError, error, refetch, isFetching } = useQuery({
    queryKey: ["ops-metrics"],
    queryFn: fetchMetrics,
    refetchInterval: 15_000,
  });

  if (isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-7 w-64 rounded bg-slate-200 animate-pulse" />
        <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
          {Array.from({ length: 10 }).map((_, idx) => (
            <div
              key={idx}
              className="h-24 rounded-lg border border-slate-200 bg-white p-4 animate-pulse"
            />
          ))}
        </div>
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="rounded-lg border border-rose-200 bg-rose-50 p-6 text-sm text-rose-800 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <AlertTriangle className="h-4 w-4" />
          <span>
            Failed to load metrics: {error instanceof Error ? error.message : "Unknown error"}
          </span>
        </div>
        <button
          type="button"
          onClick={() => refetch()}
          className="rounded-md border border-rose-300 bg-white px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-100"
        >
          Retry
        </button>
      </div>
    );
  }

  const maxTrendTotal = Math.max(
    1,
    ...data.daily_rescue_trend.map((d) => d.total_ndr)
  );

  const kpis = [
    {
      label: "Total NDR Shipments",
      value: data.total_ndr_shipments.toLocaleString(),
      badge: "Measured",
      badgeCls: "bg-slate-100 text-slate-600",
    },
    {
      label: "Customers Contacted",
      value: data.customers_contacted.toLocaleString(),
      badge: "Measured",
      badgeCls: "bg-slate-100 text-slate-600",
    },
    {
      label: "In Progress",
      value: data.conversations_in_progress.toLocaleString(),
      badge: "Active",
      badgeCls: "bg-sky-50 text-sky-700",
    },
    {
      label: "Successfully Resolved",
      value: data.successfully_resolved.toLocaleString(),
      badge: "Verified TMS",
      badgeCls: "bg-emerald-50 text-emerald-700",
    },
    {
      label: "Rescued %",
      value: `${data.rescued_percentage.toFixed(1)}%`,
      sub: `${data.rescued_shipments} rescued / ${data.customers_contacted} contacted`,
      badge: "Measured",
      badgeCls: "bg-teal-50 text-teal-700",
    },
    {
      label: "RTO Confirmed",
      value: data.rto_confirmed.toLocaleString(),
      badge: "Verified TMS",
      badgeCls: "bg-amber-50 text-amber-800",
    },
    {
      label: "Pending Human Ops",
      value: data.pending_human_intervention.toLocaleString(),
      badge: "Queue",
      badgeCls: "bg-indigo-50 text-indigo-700",
    },
    {
      label: "Avg Resolution Time",
      value:
        data.average_resolution_time_minutes !== null
          ? `${data.average_resolution_time_minutes.toFixed(1)} min`
          : "—",
      badge: "Target < 120m",
      badgeCls: "bg-slate-100 text-slate-600",
    },
    {
      label: "Est. RTO Cost Avoided",
      value: `₹${data.estimated_rto_cost_avoided_inr.toLocaleString("en-IN")}`,
      sub: `Assumes ₹${data.estimated_rto_cost_per_shipment_inr}/RTO`,
      badge: "Estimate",
      badgeCls: "bg-amber-50 text-amber-800",
    },
    {
      label: "AI Cost / Rescue",
      value: `₹${data.ai_cost_per_rescued_shipment_inr.toFixed(2)}`,
      sub: `Total AI: ₹${data.ai_cost_total_inr.toFixed(2)}`,
      badge: "Target < ₹10",
      badgeCls: "bg-teal-50 text-teal-700",
    },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900 tracking-tight">
            Operations Overview
          </h1>
          <p className="text-xs text-slate-500 mt-0.5">
            Live database telemetry across ingested NDR shipments, conversations, and verified TMS write-backs.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link
            href="/shipments"
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            Open NDR Queue
            <ArrowUpRight className="h-3.5 w-3.5" />
          </Link>
          <button
            type="button"
            onClick={() => refetch()}
            className="inline-flex items-center gap-1.5 rounded-md bg-[#0B1F3A] px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* KPI Grid */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3.5">
        {kpis.map((k) => (
          <div
            key={k.label}
            className="rounded-lg border border-slate-200 bg-white p-4 flex flex-col justify-between"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-slate-500">{k.label}</span>
              <span
                className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${k.badgeCls}`}
              >
                {k.badge}
              </span>
            </div>
            <div className="mt-2.5 text-2xl font-semibold tracking-tight tabular-nums text-slate-900">
              {k.value}
            </div>
            {k.sub && (
              <div className="mt-1 text-[11px] text-slate-500 tabular-nums">
                {k.sub}
              </div>
            )}
          </div>
        ))}
      </div>

      {/* Daily Trend & Distributions */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 rounded-lg border border-slate-200 bg-white p-5">
          <div className="flex items-center justify-between mb-4">
            <div>
              <h2 className="text-sm font-semibold text-slate-900">
                Daily Shipment Rescue Trend
              </h2>
              <p className="text-xs text-slate-500">
                Actual NDR volume vs. verified rescues and RTO confirmations by attempt date
              </p>
            </div>
            <div className="flex items-center gap-3 text-[11px] text-slate-600">
              <span className="flex items-center gap-1">
                <span className="h-2.5 w-2.5 rounded-sm bg-slate-300" /> Total NDR
              </span>
              <span className="flex items-center gap-1">
                <span className="h-2.5 w-2.5 rounded-sm bg-teal-600" /> Rescued
              </span>
              <span className="flex items-center gap-1">
                <span className="h-2.5 w-2.5 rounded-sm bg-amber-500" /> RTO
              </span>
            </div>
          </div>
          {data.daily_rescue_trend.length === 0 ? (
            <div className="h-44 flex items-center justify-center text-xs text-slate-500 border border-dashed border-slate-200 rounded-md">
              No daily shipment records ingested yet.
            </div>
          ) : (
            <div className="h-48 flex items-end gap-2 pt-4 overflow-x-auto">
              {data.daily_rescue_trend.map((pt) => {
                const totalH = Math.max(8, Math.round((pt.total_ndr / maxTrendTotal) * 140));
                const rescuedH = Math.round((pt.rescued / maxTrendTotal) * 140);
                const rtoH = Math.round((pt.rto_confirmed / maxTrendTotal) * 140);
                return (
                  <div
                    key={pt.date}
                    className="flex-1 min-w-[44px] flex flex-col items-center gap-1.5"
                    title={`${pt.date}: ${pt.total_ndr} NDR, ${pt.rescued} rescued, ${pt.rto_confirmed} RTO`}
                  >
                    <div className="w-full flex items-end justify-center gap-1 h-36">
                      <div
                        className="w-2.5 rounded-t bg-slate-300"
                        style={{ height: `${totalH}px` }}
                      />
                      <div
                        className="w-2.5 rounded-t bg-teal-600"
                        style={{ height: `${rescuedH}px` }}
                      />
                      <div
                        className="w-2.5 rounded-t bg-amber-500"
                        style={{ height: `${rtoH}px` }}
                      />
                    </div>
                    <span className="text-[10px] text-slate-500 tabular-nums">
                      {pt.date.slice(5)}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <DistributionPanel
          title="NDR Reason Distribution"
          items={data.ndr_reason_distribution}
          accentClass="bg-sky-600"
        />
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <DistributionPanel
          title="Resolution Outcome Distribution"
          items={data.resolution_outcome_distribution}
          accentClass="bg-teal-600"
        />
        <DistributionPanel
          title="Language Distribution"
          items={data.language_distribution}
          accentClass="bg-indigo-600"
        />

        <div className="rounded-lg border border-slate-200 bg-white p-5">
          <h2 className="text-sm font-semibold text-slate-900">
            Recent Operational Activity
          </h2>
          {data.recent_activity.length === 0 ? (
            <p className="mt-4 text-xs text-slate-500">No audit events recorded yet.</p>
          ) : (
            <ul className="mt-3 divide-y divide-slate-100 max-h-64 overflow-y-auto">
              {data.recent_activity.slice(0, 8).map((act) => (
                <li key={act.id} className="py-2 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-slate-800 truncate">
                      {act.event_type.replace(/_/g, " ")}
                    </span>
                    <span className="text-[10px] text-slate-400 shrink-0 tabular-nums">
                      {new Date(act.created_at).toLocaleTimeString([], {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-500 mt-0.5">
                    {act.entity_type}: {act.entity_id.slice(0, 18)} &middot; Actor:{" "}
                    {act.actor}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}
