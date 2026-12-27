import React, { useEffect, useState } from "react";
import { AlertTriangle, Check, CheckCircle2, ClipboardCopy, RefreshCw, RotateCcw } from "lucide-react";
import { api, GpuStatus, SystemIncident } from "../api/client";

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

  const ctxPairs = Object.entries(inc.context || {}).map(([k, v]) => `${k}=${String(v)}`);
  ctxPairs.push(`retries=${inc.retry_count}`);

  return [
    "### Solid Engine Bug Report",
    `- **Incident ID:** \`${inc.id}\``,
    `- **Timestamp (UTC):** \`${inc.created_at}\``,
    `- **Service / Severity:** \`${inc.service}\` / \`${inc.severity}\``,
    `- **Error Code:** \`${inc.error_code}\``,
    `- **System Health:** \`${healthParts}\``,
    `- **Context:** \`${ctxPairs.join(", ")}\``,
    `- **What Happened:** ${inc.message}`,
    "- **Sanitized Traceback / Logs:**",
    "  ```text",
    `  ${inc.traceback || "No traceback captured."}`,
    "  ```",
  ].join("\n");
}

export default function SystemAlertsPanel({ onChanged }: { onChanged?: () => void }) {
  const [incidents, setIncidents] = useState<SystemIncident[]>([]);
  const [healthMeta, setHealthMeta] = useState<{
    status: string;
    database: string;
    pgvector: string;
    redis: string;
  } | null>(null);
  const [gpu, setGpu] = useState<GpuStatus | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const load = async () => {
    try {
      const [list, h, g] = await Promise.all([
        api.listIncidents(true),
        api.health().catch(() => null),
        api.gpuStatus().catch(() => null),
      ]);
      setIncidents(list);
      setHealthMeta(h);
      setGpu(g);
    } catch {
      // Backend unreachable handled by App top banner
    }
  };

  useEffect(() => {
    load();
  }, []);

  const handleResolve = async (id: string) => {
    setBusyId(id);
    try {
      await api.resolveIncident(id);
      await load();
      onChanged?.();
    } finally {
      setBusyId(null);
    }
  };

  const handleRetry = async (id: string) => {
    setBusyId(id);
    try {
      await api.retryIncident(id);
      await load();
      onChanged?.();
    } finally {
      setBusyId(null);
    }
  };

  const handleCopy = async (inc: SystemIncident) => {
    try {
      await navigator.clipboard.writeText(buildBugReportMarkdown(inc, healthMeta, gpu));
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
          {incidents.length > 0 ? (
            <AlertTriangle className="h-5 w-5 text-rose-400" />
          ) : (
            <CheckCircle2 className="h-5 w-5 text-emerald-400" />
          )}
          <h2 className="text-base font-medium text-white">System Alerts &amp; Crash Log</h2>
          {incidents.length > 0 && (
            <span className="rounded-full border border-rose-500/40 bg-rose-500/20 px-2 py-0.5 text-xs font-medium text-rose-300">
              {incidents.length} unresolved
            </span>
          )}
        </div>
        <button
          onClick={() => load()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-700"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Refresh
        </button>
      </div>

      {incidents.length === 0 ? (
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
                    <span className="text-slate-500">{new Date(inc.created_at).toLocaleString()}</span>
                  </div>
                  <p className="text-sm text-slate-200">{inc.message}</p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    disabled={busyId === inc.id}
                    onClick={() => handleRetry(inc.id)}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600/20 px-2.5 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-600/30 disabled:opacity-50"
                  >
                    <RotateCcw className="h-3.5 w-3.5" /> Retry
                  </button>
                  <button
                    disabled={busyId === inc.id}
                    onClick={() => handleResolve(inc.id)}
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
