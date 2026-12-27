"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  LayoutDashboard,
  PackageSearch,
  MessagesSquare,
  SlidersHorizontal,
  MessageCircle,
  Menu,
  X,
} from "lucide-react";
import { useState, type ReactNode } from "react";

const NAV_ITEMS = [
  { href: "/", label: "Overview", icon: LayoutDashboard },
  { href: "/shipments", label: "NDR Queue", icon: PackageSearch },
  { href: "/conversations", label: "Conversations", icon: MessagesSquare },
  { href: "/brands", label: "Brand Rules", icon: SlidersHorizontal },
  { href: "/chat", label: "Customer Chat", icon: MessageCircle },
];

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [mobileOpen, setMobileOpen] = useState(false);

  // Customer chat route renders as a focused mobile-friendly web chat view with subtle back link
  if (pathname === "/chat") {
    return (
      <div className="min-h-screen bg-slate-100 text-slate-900">
        <header className="border-b border-slate-200 bg-white px-4 py-2.5 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-7 w-7 items-center justify-center rounded-md bg-[#0B1F3A] text-xs font-bold text-white">
              D
            </span>
            <span className="text-sm font-semibold text-slate-900">
              Dellivery Delivery Support
            </span>
          </div>
          <Link
            href="/"
            className="text-xs font-medium text-teal-700 hover:text-teal-800"
          >
            Open Ops Command Center &rarr;
          </Link>
        </header>
        {children}
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900 flex">
      {/* Deep Navy Enterprise Sidebar */}
      <aside
        className={`fixed inset-y-0 left-0 z-40 w-60 bg-[#0B1F3A] text-slate-200 flex flex-col transition-transform md:static md:translate-x-0 ${
          mobileOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="h-14 px-5 flex items-center justify-between border-b border-slate-800/80">
          <div className="flex items-center gap-2.5">
            <div className="h-7 w-7 rounded-md bg-teal-500/20 border border-teal-400/40 flex items-center justify-center text-teal-300 font-bold text-sm">
              D
            </div>
            <div>
              <div className="text-sm font-semibold tracking-tight text-white">
                Dellivery NDR Rescue
              </div>
              <div className="text-[11px] text-slate-400">Operations Console</div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setMobileOpen(false)}
            className="md:hidden text-slate-400 hover:text-white"
            aria-label="Close navigation"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <nav className="flex-1 px-3 py-4 space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active =
              item.href === "/"
                ? pathname === "/"
                : pathname.startsWith(item.href);
            return (
              <Link
                key={item.href}
                href={item.href}
                onClick={() => setMobileOpen(false)}
                className={`flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                  active
                    ? "bg-teal-600/20 text-teal-300 border border-teal-500/30"
                    : "text-slate-300 hover:bg-slate-800/60 hover:text-white"
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="p-4 border-t border-slate-800/80 text-[11px] text-slate-400 space-y-1">
          <div className="flex items-center justify-between">
            <span>TMS Rate Budget</span>
            <span className="text-teal-300 font-medium">25 req/min</span>
          </div>
          <div className="flex items-center justify-between">
            <span>Safety Guardrails</span>
            <span className="text-emerald-400 font-medium">Enforced</span>
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 min-w-0 flex flex-col">
        <header className="h-14 bg-white border-b border-slate-200 px-4 md:px-6 flex items-center justify-between sticky top-0 z-30">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              className="md:hidden p-1.5 rounded-md border border-slate-200 text-slate-600"
              aria-label="Open navigation"
            >
              <Menu className="h-4 w-4" />
            </button>
            <span className="text-xs font-medium uppercase tracking-wider text-slate-500">
              Last-Mile Recovery &amp; Intervention
            </span>
          </div>
          <div className="flex items-center gap-3">
            <Link
              href="/chat"
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <MessageCircle className="h-3.5 w-3.5 text-teal-600" />
              Customer Web Chat
            </Link>
          </div>
        </header>

        <main className="flex-1 p-4 md:p-6 max-w-[1440px] w-full mx-auto">
          {children}
        </main>
      </div>
    </div>
  );
}
