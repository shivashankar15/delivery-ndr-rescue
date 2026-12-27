const STATE_STYLES: Record<string, string> = {
  RESOLVED: "bg-emerald-50 text-emerald-700 border-emerald-200",
  REATTEMPT_SCHEDULED: "bg-emerald-50 text-emerald-700 border-emerald-200",
  SUCCEEDED: "bg-emerald-50 text-emerald-700 border-emerald-200",
  OPTED_OUT: "bg-rose-50 text-rose-700 border-rose-200",
  RTO_CONFIRMED: "bg-amber-50 text-amber-800 border-amber-200",
  CLOSED: "bg-slate-100 text-slate-700 border-slate-200",
  HUMAN_HANDOFF: "bg-indigo-50 text-indigo-700 border-indigo-200",
  NEEDS_HUMAN_REVIEW: "bg-rose-50 text-rose-700 border-rose-200",
  FAILED_VALIDATION: "bg-rose-50 text-rose-700 border-rose-200",
  ACTION_PENDING: "bg-sky-50 text-sky-700 border-sky-200",
  AWAITING_FINAL_CONFIRMATION: "bg-teal-50 text-teal-700 border-teal-200",
  COLLECTING_PAYMENT_CONFIRMATION: "bg-teal-50 text-teal-700 border-teal-200",
  COLLECTING_SLOT: "bg-sky-50 text-sky-700 border-sky-200",
  COLLECTING_ADDRESS: "bg-sky-50 text-sky-700 border-sky-200",
  COLLECTING_LANDMARK: "bg-sky-50 text-sky-700 border-sky-200",
  AWAITING_CUSTOMER: "bg-slate-100 text-slate-700 border-slate-200",
  INITIATED: "bg-slate-100 text-slate-700 border-slate-200",
  PREPAID_PENDING: "bg-teal-50 text-teal-700 border-teal-200",
};

export function StatusBadge({ value }: { value: string | null | undefined }) {
  const label = value ?? "UNSTARTED";
  const cls =
    STATE_STYLES[label] ?? "bg-slate-100 text-slate-700 border-slate-200";
  return (
    <span
      className={`inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-medium tracking-tight ${cls}`}
    >
      {label.replace(/_/g, " ")}
    </span>
  );
}

export function LanguageBadge({ lang }: { lang: string | null | undefined }) {
  if (!lang) return <span className="text-xs text-slate-400">—</span>;
  const labels: Record<string, string> = {
    en: "English",
    hi: "Hindi",
    hinglish: "Hinglish",
    ta: "Tamil",
    kn: "Kannada",
  };
  return (
    <span className="inline-flex items-center rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-medium text-slate-700">
      {labels[lang] ?? lang}
    </span>
  );
}
