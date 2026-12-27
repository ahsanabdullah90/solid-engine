import React, { useEffect, useState } from "react";
import { CalendarClock, CheckCircle2, FileText, Pencil, Shield } from "lucide-react";

import { api, type RenewalItem } from "../api/client";

const URGENCY_STYLE: Record<string, string> = {
  EXPIRED: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  CRITICAL: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  URGENT: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  UPCOMING: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  OK: "bg-slate-800 text-slate-300 border-slate-700",
};

export default function RenewalAlertsPanel() {
  const [items, setItems] = useState<RenewalItem[]>([]);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [dateValue, setDateValue] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    try {
      setItems(await api.listExpiries(90));
    } catch {
      // Backend offline: keep the panel empty instead of raising an unhandled rejection.
    }
  };

  useEffect(() => {
    load();
  }, []);

  const markStatus = async (id: string, status: "RENEWED" | "DISMISSED") => {
    setBusyId(id);
    setError(null);
    try {
      await api.setExpiryStatus(id, status);
      await load();
    } catch {
      setError("Could not update this item. Try again.");
    } finally {
      setBusyId(null);
    }
  };

  const startEdit = (item: RenewalItem) => {
    setEditingId(item.id);
    setDateValue(item.expires_on);
    setError(null);
  };

  const saveDate = async (id: string) => {
    if (!dateValue) return;
    setBusyId(id);
    setError(null);
    try {
      await api.correctExpiry(id, { expires_on: dateValue });
      setEditingId(null);
      await load();
    } catch {
      setError("Could not save the date. Check it and try again.");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2 font-medium text-white">
          <CalendarClock className="h-5 w-5 text-amber-400" />
          <span>Upcoming Document Expiries &amp; Renewals (Next 90 Days)</span>
        </div>
        <span className="inline-flex items-center gap-1 rounded-sm bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-300">
          <Shield className="h-3 w-3" /> Private files stay on this PC
        </span>
      </div>

      {error && (
        <p role="alert" className="mb-2 text-xs text-rose-300">
          {error}
        </p>
      )}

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
                  <span className="rounded-sm bg-black/30 px-1.5 py-0.5 text-[10px]">{item.document_type}</span>
                  {item.verified_by_user && (
                    <span className="rounded-sm bg-emerald-500/20 px-1.5 py-0.5 text-[10px] text-emerald-300">
                      You checked this
                    </span>
                  )}
                </div>
                <div className="mt-0.5 opacity-85">
                  Expires {item.expires_on} (
                  {item.days_remaining < 0
                    ? `${Math.abs(item.days_remaining)}d overdue`
                    : `${item.days_remaining}d remaining`}
                  )
                </div>
                {editingId === item.id && (
                  <div className="mt-2 flex items-center gap-2">
                    <input
                      type="date"
                      aria-label="Expiry date"
                      value={dateValue}
                      onChange={(e) => setDateValue(e.target.value)}
                      className="rounded-sm border border-slate-600 bg-slate-950 px-2 py-1 text-slate-100"
                    />
                    <button
                      onClick={() => saveDate(item.id)}
                      disabled={busyId === item.id || !dateValue}
                      className="rounded-sm bg-sky-600/80 px-2.5 py-1 text-white hover:bg-sky-500 disabled:opacity-50"
                    >
                      Save
                    </button>
                    <button
                      onClick={() => setEditingId(null)}
                      disabled={busyId === item.id}
                      className="rounded-sm bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700 disabled:opacity-50"
                    >
                      Cancel
                    </button>
                  </div>
                )}
              </div>
              <div className="flex items-center gap-2">
                {item.asset_id && (
                  <a
                    href={`/api/assets/${item.asset_id}/preview`}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded-sm bg-slate-900/70 px-2 py-1 text-slate-200 hover:bg-slate-800"
                  >
                    <FileText className="h-3 w-3" /> View
                  </a>
                )}
                <button
                  onClick={() => startEdit(item)}
                  disabled={busyId === item.id}
                  className="inline-flex items-center gap-1 rounded-sm bg-slate-900/70 px-2 py-1 text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                >
                  <Pencil className="h-3 w-3" /> Edit date
                </button>
                <button
                  onClick={() => markStatus(item.id, "RENEWED")}
                  disabled={busyId === item.id}
                  className="inline-flex items-center gap-1 rounded-sm bg-emerald-600/80 px-2.5 py-1 text-white hover:bg-emerald-500 disabled:opacity-50"
                >
                  <CheckCircle2 className="h-3 w-3" /> Renewed
                </button>
                <button
                  onClick={() => markStatus(item.id, "DISMISSED")}
                  disabled={busyId === item.id}
                  className="rounded-sm bg-slate-900/70 px-2 py-1 text-slate-300 hover:bg-slate-800 disabled:opacity-50"
                >
                  Dismiss
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}