import React, { useEffect, useState } from "react";
import { CalendarClock, CheckCircle2, FileText, Shield } from "lucide-react";

interface RenewalItem {
  id: string;
  asset_id: string | null;
  document_type: string;
  title: string;
  expires_on: string;
  days_remaining: number;
  urgency: "EXPIRED" | "CRITICAL" | "URGENT" | "UPCOMING" | "OK";
  snippet: string | null;
}

const URGENCY_STYLE: Record<string, string> = {
  EXPIRED: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  CRITICAL: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  URGENT: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  UPCOMING: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  OK: "bg-slate-800 text-slate-300 border-slate-700",
};

export default function RenewalAlertsPanel() {
  const [items, setItems] = useState<RenewalItem[]>([]);

  const load = async () => {
    try {
      const res = await fetch("/api/expiries?within_days=90");
      if (res.ok) setItems(await res.json());
    } catch {
      // Backend offline: keep the panel empty instead of raising an unhandled rejection.
    }
  };

  useEffect(() => {
    load();
  }, []);

  const markStatus = async (id: string, status: "RENEWED" | "DISMISSED") => {
    await fetch(`/api/expiries/${id}/status`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    });
    await load();
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2 font-medium text-white">
          <CalendarClock className="h-5 w-5 text-amber-400" />
          <span>Upcoming Document Expiries &amp; Renewals (Next 90 Days)</span>
        </div>
        <span className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-300">
          <Shield className="h-3 w-3" /> 100% Local Extraction
        </span>
      </div>

      {items.length === 0 ? (
        <p className="text-xs text-slate-500">No passports, IDs, policies, or warranties expiring in the next 90 days.</p>
      ) : (
        <div className="space-y-2">
          {items.map((item) => (
            <div
              key={item.id}
              className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3 text-xs ${
                URGENCY_STYLE[item.urgency] || URGENCY_STYLE.OK
              }`}
            >
              <div>
                <div className="flex items-center gap-2 font-medium">
                  <span>{item.title}</span>
                  <span className="rounded bg-black/30 px-1.5 py-0.5 text-[10px]">{item.document_type}</span>
                </div>
                <div className="mt-0.5 opacity-85">
                  Expires {item.expires_on} (
                  {item.days_remaining < 0
                    ? `${Math.abs(item.days_remaining)}d overdue`
                    : `${item.days_remaining}d remaining`}
                  )
                </div>
              </div>
              <div className="flex items-center gap-2">
                {item.asset_id && (
                  <a
                    href={`/api/assets/${item.asset_id}/preview`}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded bg-slate-900/70 px-2 py-1 text-slate-200 hover:bg-slate-800"
                  >
                    <FileText className="h-3 w-3" /> View
                  </a>
                )}
                <button
                  onClick={() => markStatus(item.id, "RENEWED")}
                  className="inline-flex items-center gap-1 rounded bg-emerald-600/80 px-2.5 py-1 text-white hover:bg-emerald-500"
                >
                  <CheckCircle2 className="h-3 w-3" /> Renewed
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
