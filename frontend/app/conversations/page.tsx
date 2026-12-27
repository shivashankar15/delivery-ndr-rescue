"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { RefreshCw, UserCheck, Bot } from "lucide-react";
import { fetchConversations } from "@/lib/api";
import { LanguageBadge, StatusBadge } from "@/components/StatusBadge";

export default function ConversationsListPage() {
  const [filterMode, setFilterMode] = useState<"all" | "human" | "handoff">("all");
  const [page, setPage] = useState(1);

  const query = useQuery({
    queryKey: ["ops-conversations", filterMode, page],
    queryFn: () =>
      fetchConversations({
        human_takeover: filterMode === "human" ? true : undefined,
        state: filterMode === "handoff" ? "HUMAN_HANDOFF" : undefined,
        page,
        per_page: 20,
      }),
    refetchInterval: 8000,
  });

  const data = query.data;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900 tracking-tight">
            Conversations
          </h1>
          <p className="text-xs text-slate-500 mt-0.5">
            Monitor active AI threads, escalations, and human operator takeovers.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-md border border-slate-200 bg-white p-0.5 text-xs">
            {[
              { id: "all", label: "All" },
              { id: "handoff", label: "Needs Ops" },
              { id: "human", label: "Human Takeover" },
            ].map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => {
                  setFilterMode(tab.id as "all" | "human" | "handoff");
                  setPage(1);
                }}
                className={`rounded px-2.5 py-1 font-medium ${
                  filterMode === tab.id
                    ? "bg-[#0B1F3A] text-white"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={() => query.refetch()}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${query.isFetching ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      <div className="rounded-lg border border-slate-200 bg-white divide-y divide-slate-100">
        {query.isLoading ? (
          <div className="p-8 text-center text-xs text-slate-500">
            Loading conversations...
          </div>
        ) : !data || data.items.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">
            No conversations found for this view. Start one via Customer Web Chat or NDR polling.
          </div>
        ) : (
          data.items.map((c) => (
            <Link
              key={c.id}
              href={`/conversations/${c.id}`}
              className="flex flex-wrap items-center justify-between gap-4 p-4 hover:bg-slate-50/80 transition-colors"
            >
              <div className="space-y-1">
                <div className="flex items-center gap-2.5">
                  <span className="font-mono text-sm font-semibold text-slate-900">
                    {c.awb}
                  </span>
                  <StatusBadge value={c.state} />
                  <LanguageBadge lang={c.detected_language} />
                  {c.reminder_sent && (
                    <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-800 border border-amber-200">
                      Reminder Sent
                    </span>
                  )}
                </div>
                <div className="text-xs text-slate-500">
                  {c.brand} &middot; {c.city} &middot; {c.reason_code.replace(/_/g, " ")} &middot;{" "}
                  {c.turn_count} customer turns
                </div>
              </div>

              <div className="flex items-center gap-4 text-xs">
                {c.human_takeover ? (
                  <span className="inline-flex items-center gap-1.5 rounded-md bg-indigo-50 border border-indigo-200 px-2.5 py-1 text-indigo-700 font-medium">
                    <UserCheck className="h-3.5 w-3.5" />
                    {c.assigned_operator ?? "Human Ops"}
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1.5 rounded-md bg-teal-50 border border-teal-200 px-2.5 py-1 text-teal-700 font-medium">
                    <Bot className="h-3.5 w-3.5" />
                    AI Active
                  </span>
                )}
                <span className="text-[11px] text-slate-400 tabular-nums">
                  {new Date(c.updated_at).toLocaleString([], {
                    month: "short",
                    day: "numeric",
                    hour: "2-digit",
                    minute: "2-digit",
                  })}
                </span>
              </div>
            </Link>
          ))
        )}
      </div>
    </div>
  );
}
