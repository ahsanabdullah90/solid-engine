import React, { useEffect, useState } from "react";
import { AlertOctagon, AlertTriangle, CheckCircle2, FolderX, RefreshCw, ShieldCheck } from "lucide-react";
import { api, ProjectHealthReport } from "../api/client";

const BADGE_STYLE: Record<string, string> = {
  GIT_SYNCED: "bg-emerald-500/15 text-emerald-300",
  CLOUD_SYNCED: "bg-emerald-500/15 text-emerald-300",
  GIT_DIRTY: "bg-amber-500/15 text-amber-300",
  GIT_NO_REMOTE: "bg-amber-500/15 text-amber-300",
  UNBACKED_UP: "bg-rose-500/15 text-rose-300",
  FOLDER_MISSING: "bg-rose-500/20 text-rose-200",
};

export default function ProjectHealthPanel() {
  const [report, setReport] = useState<ProjectHealthReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadReport = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.projectHealth();
      setReport(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadReport();
  }, []);

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900 p-5 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 font-medium text-white">
          <ShieldCheck className="h-5 w-5 text-sky-400" />
          <span>Project Backup &amp; Staleness Monitor</span>
          {report && (
            <span
              className={`rounded-full px-2.5 py-0.5 text-xs ${
                report.overall_status === "HEALTHY"
                  ? "bg-emerald-500/15 text-emerald-300"
                  : report.overall_status === "WARNING"
                  ? "bg-amber-500/15 text-amber-300"
                  : "bg-rose-500/20 text-rose-300"
              }`}
            >
              {report.overall_status}
            </span>
          )}
        </div>
        <button
          disabled={loading}
          onClick={loadReport}
          className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-700"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} /> Check Now
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
          Failed to load project health report: {error}
        </div>
      )}

      {/* Active Alerts */}
      {report && report.alerts.length > 0 && (
        <div className="space-y-2">
          {report.alerts.map((a, idx) => (
            <div
              key={`${a.code}-${a.target_id}-${idx}`}
              className={`flex items-start gap-2.5 rounded-lg border p-3 text-xs ${
                a.severity === "CRITICAL"
                  ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
                  : a.severity === "WARNING"
                  ? "border-amber-500/40 bg-amber-500/10 text-amber-200"
                  : "border-slate-700 bg-slate-950/60 text-slate-300"
              }`}
            >
              {a.severity === "CRITICAL" ? (
                <AlertOctagon className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
              ) : (
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
              )}
              <div>
                <div className="font-medium">{a.title}</div>
                <div className="opacity-80">{a.detail}</div>
              </div>
            </div>
          ))}
        </div>
      )}

      {report && report.alerts.length === 0 && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-200">
          <CheckCircle2 className="h-4 w-4" /> All active projects are backed up, watched folders are fresh, and zero files are missing.
        </div>
      )}

      {/* Per-Project Backup Table */}
      {report && report.projects.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-slate-400">
              <tr>
                <th className="py-2 pr-3">Project</th>
                <th className="py-2 pr-3">Backup Status</th>
                <th className="py-2 pr-3">Activity</th>
                <th className="py-2 text-right">Files / Missing</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {report.projects.map((p) => (
                <tr key={p.project_id}>
                  <td className="py-2.5 pr-3">
                    <div className="font-medium text-white">{p.name}</div>
                    <div className="text-slate-500">{p.canonical_folder || "No canonical folder"}</div>
                  </td>
                  <td className="py-2.5 pr-3">
                    <span className={`rounded-sm px-2 py-0.5 font-medium ${BADGE_STYLE[p.backup_status] || "bg-slate-800 text-slate-300"}`}>
                      {p.backup_status}
                    </span>
                  </td>
                  <td className="py-2.5 pr-3 text-slate-300">
                    {p.days_since_activity !== null ? `${p.days_since_activity}d ago` : "—"}
                    {p.is_stale && <span className="ml-1.5 rounded-sm bg-slate-800 px-1.5 py-0.5 text-amber-300">Stale</span>}
                  </td>
                  <td className="py-2.5 text-right text-slate-300">
                    {p.linked_assets} linked
                    {p.missing_assets > 0 && (
                      <span className="ml-2 inline-flex items-center gap-1 text-rose-400">
                        <FolderX className="h-3 w-3" /> {p.missing_assets} missing
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
