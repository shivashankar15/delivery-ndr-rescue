"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { ArrowUpDown, RefreshCw, Search, AlertTriangle } from "lucide-react";
import { fetchShipments } from "@/lib/api";
import { LanguageBadge, StatusBadge } from "@/components/StatusBadge";

const REASONS = [
  "CUSTOMER_NOT_REACHABLE",
  "ADDRESS_ISSUE",
  "FUTURE_DELIVERY_REQUESTED",
  "CUSTOMER_REFUSED",
  "COD_NOT_READY",
];

const STATES = [
  "INITIATED",
  "AWAITING_CUSTOMER",
  "COLLECTING_SLOT",
  "COLLECTING_ADDRESS",
  "COLLECTING_LANDMARK",
  "COLLECTING_PAYMENT_CONFIRMATION",
  "AWAITING_FINAL_CONFIRMATION",
  "ACTION_PENDING",
  "RESOLVED",
  "HUMAN_HANDOFF",
  "CLOSED",
  "OPTED_OUT",
];

export default function ShipmentsQueuePage() {
  const [searchAwb, setSearchAwb] = useState("");
  const [reasonCode, setReasonCode] = useState("");
  const [state, setState] = useState("");
  const [brand, setBrand] = useState("");
  const [language, setLanguage] = useState("");
  const [city, setCity] = useState("");
  const [paymentMode, setPaymentMode] = useState("");
  const [ownership, setOwnership] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [sortBy, setSortBy] = useState("last_activity_at");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(1);

  const query = useQuery({
    queryKey: [
      "ops-shipments",
      searchAwb,
      reasonCode,
      state,
      brand,
      language,
      city,
      paymentMode,
      ownership,
      dateFrom,
      dateTo,
      sortBy,
      sortDir,
      page,
    ],
    queryFn: () =>
      fetchShipments({
        search_awb: searchAwb || undefined,
        reason_code: reasonCode || undefined,
        state: state || undefined,
        brand: brand || undefined,
        language: language || undefined,
        city: city || undefined,
        payment_mode: paymentMode || undefined,
        ownership: ownership || undefined,
        date_from: dateFrom ? `${dateFrom}T00:00:00Z` : undefined,
        date_to: dateTo ? `${dateTo}T23:59:59Z` : undefined,
        sort_by: sortBy,
        sort_dir: sortDir,
        page,
        per_page: 20,
      }),
  });

  function toggleSort(col: string) {
    if (sortBy === col) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortBy(col);
      setSortDir("desc");
    }
    setPage(1);
  }

  function resetFilters() {
    setSearchAwb("");
    setReasonCode("");
    setState("");
    setBrand("");
    setLanguage("");
    setCity("");
    setPaymentMode("");
    setOwnership("");
    setDateFrom("");
    setDateTo("");
    setPage(1);
  }

  const data = query.data;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900 tracking-tight">
            Live NDR Shipment Queue
          </h1>
          <p className="text-xs text-slate-500 mt-0.5">
            PII-safe queue with masked customer identifiers, live conversation states, and intervention links.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={resetFilters}
            className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            Clear Filters
          </button>
          <button
            type="button"
            onClick={() => query.refetch()}
            className="inline-flex items-center gap-1.5 rounded-md bg-[#0B1F3A] px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${query.isFetching ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* Filters */}
      <div className="rounded-lg border border-slate-200 bg-white p-4 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
        <div className="relative col-span-2 sm:col-span-1">
          <Search className="h-3.5 w-3.5 text-slate-400 absolute left-2.5 top-2.5" />
          <input
            type="text"
            placeholder="Search AWB..."
            value={searchAwb}
            onChange={(e) => {
              setSearchAwb(e.target.value);
              setPage(1);
            }}
            className="w-full rounded-md border border-slate-200 pl-8 pr-3 py-1.5 text-xs focus:border-teal-600 focus:outline-none"
          />
        </div>

        <select
          value={reasonCode}
          onChange={(e) => {
            setReasonCode(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        >
          <option value="">All NDR Reasons</option>
          {REASONS.map((r) => (
            <option key={r} value={r}>
              {r.replace(/_/g, " ")}
            </option>
          ))}
        </select>

        <select
          value={state}
          onChange={(e) => {
            setState(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        >
          <option value="">All Conversation States</option>
          {STATES.map((s) => (
            <option key={s} value={s}>
              {s.replace(/_/g, " ")}
            </option>
          ))}
        </select>

        <select
          value={brand}
          onChange={(e) => {
            setBrand(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        >
          <option value="">All Brands</option>
          {(data?.available_brands ?? []).map((b) => (
            <option key={b} value={b}>
              {b}
            </option>
          ))}
        </select>

        <select
          value={language}
          onChange={(e) => {
            setLanguage(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        >
          <option value="">All Languages</option>
          <option value="en">English</option>
          <option value="hi">Hindi</option>
          <option value="hinglish">Hinglish</option>
          <option value="ta">Tamil</option>
          <option value="kn">Kannada</option>
        </select>

        <select
          value={city}
          onChange={(e) => {
            setCity(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        >
          <option value="">All Cities</option>
          {(data?.available_cities ?? []).map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>

        <select
          value={paymentMode}
          onChange={(e) => {
            setPaymentMode(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        >
          <option value="">All Payment Modes</option>
          <option value="COD">COD</option>
          <option value="PREPAID_PENDING">PREPAID PENDING</option>
          <option value="PREPAID">PREPAID</option>
        </select>

        <select
          value={ownership}
          onChange={(e) => {
            setOwnership(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        >
          <option value="">All Ownership</option>
          <option value="AI">AI Agent</option>
          <option value="HUMAN">Human Operator</option>
          <option value="UNASSIGNED">Unstarted</option>
        </select>

        <input
          type="date"
          aria-label="Date from"
          value={dateFrom}
          onChange={(e) => {
            setDateFrom(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        />
        <input
          type="date"
          aria-label="Date to"
          value={dateTo}
          onChange={(e) => {
            setDateTo(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
        />
      </div>

      {query.isError && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-xs text-rose-800 flex items-center gap-2">
          <AlertTriangle className="h-4 w-4" />
          <span>{query.error instanceof Error ? query.error.message : "Failed to load queue"}</span>
        </div>
      )}

      {/* Table */}
      <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600 uppercase tracking-wider">
                <th className="px-2.5 py-2.5">
                  <button type="button" onClick={() => toggleSort("awb")} className="inline-flex items-center gap-1">
                    AWB <ArrowUpDown className="h-3 w-3" />
                  </button>
                </th>
                <th className="px-2.5 py-2.5">
                  <button type="button" onClick={() => toggleSort("brand")} className="inline-flex items-center gap-1">
                    Brand <ArrowUpDown className="h-3 w-3" />
                  </button>
                </th>
                <th className="px-2.5 py-2.5">Customer</th>
                <th className="px-2.5 py-2.5">City</th>
                <th className="px-2.5 py-2.5">NDR Reason</th>
                <th className="px-2 py-2.5">Att</th>
                <th className="px-2.5 py-2.5">Pay</th>
                <th className="px-2.5 py-2.5">Conversation</th>
                <th className="px-2.5 py-2.5">Owner</th>
                <th className="px-2.5 py-2.5">
                  <button type="button" onClick={() => toggleSort("last_activity_at")} className="inline-flex items-center gap-1">
                    Activity <ArrowUpDown className="h-3 w-3" />
                  </button>
                </th>
                <th className="px-2.5 py-2.5">Resolution</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {query.isLoading ? (
                <tr>
                  <td colSpan={11} className="px-4 py-10 text-center text-slate-500">
                    Loading shipments...
                  </td>
                </tr>
              ) : !data || data.items.length === 0 ? (
                <tr>
                  <td colSpan={11} className="px-4 py-10 text-center text-slate-500">
                    No NDR shipments match the active filters.
                  </td>
                </tr>
              ) : (
                data.items.map((row) => (
                  <tr key={row.awb} className="hover:bg-slate-50/80">
                    <td className="px-2.5 py-2 font-mono font-medium text-slate-900 whitespace-nowrap">
                      <Link
                        href={`/shipments/${encodeURIComponent(row.awb)}`}
                        className="text-teal-700 hover:underline"
                      >
                        {row.awb}
                      </Link>
                    </td>
                    <td className="px-2.5 py-2 text-slate-700">{row.brand}</td>
                    <td className="px-2.5 py-2 font-mono text-slate-600 whitespace-nowrap">
                      {row.customer_identifier}
                    </td>
                    <td className="px-2.5 py-2 text-slate-700">{row.city}</td>
                    <td className="px-2.5 py-2">
                      <div className="font-medium text-slate-800">
                        {row.reason_code.replace(/_/g, " ")}
                      </div>
                      <div className="text-[11px] text-slate-500 truncate max-w-[135px]">
                        {row.courier_remark}
                      </div>
                    </td>
                    <td className="px-2.5 py-2 tabular-nums text-slate-700">
                      #{row.attempt_no}
                    </td>
                    <td className="px-2.5 py-2 whitespace-nowrap">
                      <div className="font-medium text-slate-800">{row.payment_mode}</div>
                      <div className="text-[11px] text-slate-500 tabular-nums">
                        ₹{row.cod_amount}
                      </div>
                    </td>
                    <td className="px-2.5 py-2 space-y-1">
                      <div>
                        <StatusBadge value={row.conversation_state} />
                      </div>
                      <div>
                        <LanguageBadge lang={row.detected_language} />
                      </div>
                    </td>
                    <td className="px-2.5 py-2">
                      {row.ownership === "HUMAN" ? (
                        <span className="inline-flex flex-col">
                          <span className="text-indigo-700 font-medium">Human</span>
                          <span className="text-[11px] text-slate-500 truncate max-w-[100px]">
                            {row.assigned_operator ?? "Ops"}
                          </span>
                        </span>
                      ) : row.ownership === "AI" ? (
                        <span className="text-teal-700 font-medium">AI Agent</span>
                      ) : (
                        <span className="text-slate-400">Unassigned</span>
                      )}
                    </td>
                    <td className="px-2.5 py-2 tabular-nums text-slate-600 whitespace-nowrap">
                      {new Date(row.last_activity_at).toLocaleString([], {
                        month: "short",
                        day: "numeric",
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </td>
                    <td className="px-2.5 py-2">
                      <div className="flex flex-col gap-1">
                        <StatusBadge value={row.tms_status} />
                        {row.conversation_id && (
                          <Link
                            href={`/conversations/${row.conversation_id}`}
                            className="text-[11px] font-medium text-sky-700 hover:underline whitespace-nowrap"
                          >
                            Open Thread &rarr;
                          </Link>
                        )}
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {data && (
          <div className="border-t border-slate-200 px-4 py-3 flex items-center justify-between text-xs text-slate-600 bg-slate-50/50">
            <span>
              Showing page {data.page} of {data.total_pages} ({data.total} total shipments)
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="rounded border border-slate-200 bg-white px-2.5 py-1 disabled:opacity-40"
              >
                Previous
              </button>
              <button
                type="button"
                disabled={page >= data.total_pages}
                onClick={() => setPage((p) => p + 1)}
                className="rounded border border-slate-200 bg-white px-2.5 py-1 disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
