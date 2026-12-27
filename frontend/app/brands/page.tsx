"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Lock, Save, CheckCircle2 } from "lucide-react";
import { fetchBrands, updateBrandConfig } from "@/lib/api";
import type { BrandConfig, LanguageCode } from "@/types";

const ALL_LANGS: LanguageCode[] = ["en", "hi", "hinglish", "ta", "kn"];
const ALL_ACTIONS: Array<"reattempt" | "address_update" | "payment-mode" | "rto"> = [
  "reattempt",
  "address_update",
  "payment-mode",
  "rto",
];

function BrandEditorCard({
  brand,
  onSaved,
}: {
  brand: BrandConfig;
  onSaved: (updated: BrandConfig) => void;
}) {
  const [tone, setTone] = useState(brand.tone);
  const [langs, setLangs] = useState<LanguageCode[]>(brand.supported_languages);
  const [actions, setActions] = useState(brand.allowed_actions);
  const [reminderEnabled, setReminderEnabled] = useState(brand.reminder_enabled);
  const [reminderAfter, setReminderAfter] = useState(
    brand.reminder_after_seconds ? String(brand.reminder_after_seconds) : ""
  );
  const [savedBanner, setSavedBanner] = useState(false);

  const mut = useMutation({
    mutationFn: () =>
      updateBrandConfig(brand.brand_name, {
        tone,
        supported_languages: langs,
        allowed_actions: actions,
        reminder_enabled: reminderEnabled,
        reminder_after_seconds: reminderAfter ? Number(reminderAfter) : null,
      }),
    onSuccess: (updated) => {
      setSavedBanner(true);
      onSaved(updated);
      setTimeout(() => setSavedBanner(false), 2500);
    },
  });

  function toggleLang(l: LanguageCode) {
    setLangs((prev) =>
      prev.includes(l) ? (prev.length > 1 ? prev.filter((x) => x !== l) : prev) : [...prev, l]
    );
  }

  function toggleAction(a: "reattempt" | "address_update" | "payment-mode" | "rto") {
    setActions((prev) =>
      prev.includes(a) ? (prev.length > 1 ? prev.filter((x) => x !== a) : prev) : [...prev, a]
    );
  }

  return (
    <div className="rounded-lg border border-slate-200 bg-white p-4 space-y-3 text-xs">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold text-slate-900">{brand.brand_name}</h3>
        {savedBanner && (
          <span className="inline-flex items-center gap-1 text-emerald-700 font-medium">
            <CheckCircle2 className="h-3.5 w-3.5" /> Saved
          </span>
        )}
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label className="block text-slate-500 mb-1">Communication Tone</label>
          <select
            value={tone}
            onChange={(e) => setTone(e.target.value as BrandConfig["tone"])}
            className="w-full rounded border border-slate-200 px-2.5 py-1.5 bg-white"
          >
            <option value="empathetic_concise">Empathetic &amp; Concise</option>
            <option value="formal">Formal</option>
            <option value="friendly">Friendly</option>
          </select>
        </div>

        <div>
          <label className="block text-slate-500 mb-1">
            Reminder Override (seconds, optional)
          </label>
          <input
            type="number"
            min={10}
            max={86400}
            placeholder="Global default (1800s)"
            value={reminderAfter}
            onChange={(e) => setReminderAfter(e.target.value)}
            className="w-full rounded border border-slate-200 px-2.5 py-1.5"
          />
        </div>
      </div>

      <div>
        <span className="block text-slate-500 mb-1.5">Supported Languages</span>
        <div className="flex flex-wrap gap-2">
          {ALL_LANGS.map((l) => (
            <button
              key={l}
              type="button"
              onClick={() => toggleLang(l)}
              className={`rounded border px-2.5 py-1 font-medium ${
                langs.includes(l)
                  ? "bg-teal-50 border-teal-500 text-teal-800"
                  : "bg-white border-slate-200 text-slate-500"
              }`}
            >
              {l}
            </button>
          ))}
        </div>
      </div>

      <div>
        <span className="block text-slate-500 mb-1.5">Allowed Rescue Actions</span>
        <div className="flex flex-wrap gap-2">
          {ALL_ACTIONS.map((a) => (
            <button
              key={a}
              type="button"
              onClick={() => toggleAction(a)}
              className={`rounded border px-2.5 py-1 font-medium ${
                actions.includes(a)
                  ? "bg-sky-50 border-sky-500 text-sky-800"
                  : "bg-white border-slate-200 text-slate-500"
              }`}
            >
              {a}
            </button>
          ))}
        </div>
      </div>

      <div className="flex items-center justify-between pt-2 border-t border-slate-100">
        <label className="inline-flex items-center gap-2 text-slate-700">
          <input
            type="checkbox"
            checked={reminderEnabled}
            onChange={(e) => setReminderEnabled(e.target.checked)}
          />
          One-time reminder enabled
        </label>
        <button
          type="button"
          disabled={mut.isPending}
          onClick={() => mut.mutate()}
          className="inline-flex items-center gap-1.5 rounded-md bg-[#0B1F3A] px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
        >
          <Save className="h-3.5 w-3.5" />
          Save Policy
        </button>
      </div>
    </div>
  );
}

export default function BrandsPage() {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: ["ops-brands"], queryFn: fetchBrands });

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold text-slate-900 tracking-tight">
          Brand Configuration
        </h1>
        <p className="text-xs text-slate-500 mt-0.5">
          Configure brand-level tone, languages, allowed actions, and reminders. Mandatory compliance guardrails cannot be overridden.
        </p>
      </div>

      <div className="rounded-lg border border-slate-200 bg-slate-900 text-slate-100 p-4 text-xs space-y-2">
        <div className="flex items-center gap-2 font-semibold text-teal-300">
          <Lock className="h-4 w-4" />
          Locked Platform Safety Guardrails (Non-Overridable)
        </div>
        <ul className="grid grid-cols-1 md:grid-cols-2 gap-1.5 text-slate-300 list-disc list-inside">
          {(query.data?.[0]?.mandatory_safety_policies ?? [
            "STOP / opt-out immediately suppresses all outreach",
            "Never promise discounts, refunds, or free delivery",
            "Never double-book a delivery re-attempt",
            "Never expose PII in external LLM prompts or logs",
          ]).map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      </div>

      {query.isLoading ? (
        <div className="text-xs text-slate-500">Loading brand configurations...</div>
      ) : !query.data || query.data.length === 0 ? (
        <div className="rounded-lg border border-slate-200 bg-white p-6 text-xs text-slate-500">
          No brands ingested yet. Brands appear automatically as NDR shipments are ingested.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {query.data.map((brand) => (
            <BrandEditorCard
              key={brand.brand_name}
              brand={brand}
              onSaved={() => queryClient.invalidateQueries({ queryKey: ["ops-brands"] })}
            />
          ))}
        </div>
      )}
    </div>
  );
}
