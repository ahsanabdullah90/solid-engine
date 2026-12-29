import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, CheckCircle2, ClipboardCopy, RefreshCw, RotateCcw } from "lucide-react";
import { api, errorMessage, GpuStatus, SystemIncident } from "../api/client";
import { askAgain, gpuStatusQuery, healthQuery, incidentsQuery } from "../api/queries";

const SEVERITY_BADGE: Record<string, string> = {
  CRITICAL: "border-rose-500/40 bg-rose-500/20 text-rose-300",
  ERROR: "border-rose-500/30 bg-rose-500/15 text-rose-300",
  WARNING: "border-amber-500/30 bg-amber-500/15 text-amber-300",
};

function buildBugReportMarkdown(
  inc: SystemIncident,
  healthMeta: { status: string; database: string; pgvector: string; redis: string } | null,
  gpu: GpuStatus | null
): string {
  const healthParts = [
    `db=${healthMeta?.database ?? "unknown"}`,
    `pgvector=${healthMeta?.pgvector ?? "unknown"}`,
    `redis=${healthMeta?.redis ?? "unknown"}`,
    `gpu=${gpu ? `${gpu.device_name} (${gpu.vram_used_mb}/${gpu.vram_total_mb} MB)` : "unknown"}`,
  ].join(" | ");

  const ctxPairs = Object.entries(inc.shared.context).map(([k, v]) => `${k}=${String(v)}`);
  ctxPairs.push(`retries=${inc.retry_count}`);

  return [
    "### Solid Engine Bug Report",
    `- **Incident ID:** \`${inc.id}\``,
    `- **Timestamp (UTC):** \`${inc.created_at}\``,
    `- **Service / Severity:** \`${inc.service}\` / \`${inc.severity}\``,
    `- **Error Code:** \`${inc.error_code}\``,
    `- **System Health:** \`${healthParts}\``,
    `- **Context:** \`${ctxPairs.join(", ")}\``,
    `- **What Happened:** ${inc.shared.message}`,
    "- **Sanitized Traceback / Logs:**",
    "  ```text",
    `  ${inc.shared.traceback || "No traceback captured."}`,
    "  ```",
  ].join("\n");
}

export default function SystemAlertsPanel() {
  const client = useQueryClient();
  const list = useQuery(incidentsQuery);
  const health = useQuery(healthQuery);
  const gpu = useQuery(gpuStatusQuery);
  const incidents = list.data ?? [];
  const [busyId, setBusyId] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  /** The buttons stay off until the list shown is the one after the action. */
  const act = async (id: string, what: string, call: () => Promise<unknown>) => {
    setBusyId(id);
    setActionError(null);
    try {
      await call();
    } catch (err) {
      setActionError(`Could not ${what} this alert: ${errorMessage(err)}`);
    }
    await askAgain(client);
    setBusyId(null);
  };

  const handleCopy = async (inc: SystemIncident) => {
    try {
      await navigator.clipboard.writeText(buildBugReportMarkdown(
          inc,
          health.isError ? null : (health.data ?? null),
          gpu.isError ? null : (gpu.data ?? null)
        ));
      setCopiedId(inc.id);
      window.setTimeout(() => setCopiedId((cur) => (cur === inc.id ? null : cur)), 2500);
    } catch {
      // Clipboard unavailable
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          {/* The green tick only when the list is in, current and empty. */}
          {list.data && !list.isError && incidents.length === 0 ? (
            <CheckCircle2 className="h-5 w-5 text-emerald-400" />
          ) : (
            <AlertTriangle className={`h-5 w-5 ${incidents.length > 0 ? "text-rose-400" : "text-amber-400"}`} />
          )}
          <h2 className="text-base font-medium text-white">System Alerts &amp; Crash Log</h2>
          {incidents.length > 0 && (
            <span className="rounded-full border border-rose-500/40 bg-rose-500/20 px-2 py-0.5 text-xs font-medium text-rose-300">
              {incidents.length} unresolved
            </span>
          )}
        </div>
        <button
          onClick={() => void list.refetch()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-700"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Refresh
        </button>
      </div>

      {actionError && (
        <p role="alert" className="mt-3 text-xs text-rose-300">
          {actionError}
        </p>
      )}
      {list.isError && (
        <p role="alert" className="mt-3 text-xs text-amber-200">
          Could not load the alerts ({errorMessage(list.error)}).
          {list.data ? " What you see may be old." : ""}
        </p>
      )}

      {!list.data ? (
        !list.isError && <p className="mt-3 text-xs text-slate-400">Loading…</p>
      ) : incidents.length === 0 ? (
        <p className="mt-3 text-xs text-slate-400">
          No unresolved crashes or bounded loop halts. Offline crash fallback log: <code>.solid_cache/logs/crash_report.jsonl</code>.
        </p>
      ) : (
        <div className="mt-4 space-y-3">
          {incidents.map((inc) => (
            <div key={inc.id} className="rounded-lg border border-slate-800 bg-slate-950 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span
                      className={`rounded border px-2 py-0.5 font-semibold ${
                        SEVERITY_BADGE[inc.severity] ?? SEVERITY_BADGE.ERROR
                      }`}
                    >
                      {inc.severity}
                    </span>
                    <span className="rounded-sm bg-slate-800 px-2 py-0.5 font-mono text-slate-200">
                      {inc.service}
                    </span>
                    <span className="font-mono text-sky-300">{inc.error_code}</span>
                    <span className="text-slate-500">{inc.created_at && new Date(inc.created_at).toLocaleString()}</span>
                  </div>
                  <p className="text-sm text-slate-200">{inc.message}</p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    disabled={busyId !== null || list.isRefetchError}
                    onClick={() => act(inc.id, "retry", () => api.retryIncident(inc.id))}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600/20 px-2.5 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-600/30 disabled:opacity-50"
                  >
                    <RotateCcw className="h-3.5 w-3.5" /> Retry
                  </button>
                  <button
                    disabled={busyId !== null || list.isRefetchError}
                    onClick={() => act(inc.id, "resolve", () => api.resolveIncident(inc.id))}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
                  >
                    <Check className="h-3.5 w-3.5" /> Mark Resolved
                  </button>
                  <button
                    onClick={() => handleCopy(inc)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
                  >
                    {copiedId === inc.id ? (
                      <Check className="h-3.5 w-3.5 text-emerald-400" />
                    ) : (
                      <ClipboardCopy className="h-3.5 w-3.5" />
                    )}
                    {copiedId === inc.id ? "Copied!" : "Copy Bug Report"}
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
