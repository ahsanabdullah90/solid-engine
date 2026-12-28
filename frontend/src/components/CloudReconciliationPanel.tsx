import React, { useCallback, useEffect, useState } from "react";

type SyncState =
  | "ALL"
  | "SYNCED_VERIFIED"
  | "NEEDS_UPLOAD"
  | "NEEDS_CLOUD_UPDATE"
  | "CONFLICT"
  | "REMOTE_ONLY"
  | "LOCAL_OFFLOADED";

interface CloudStatus {
  rclone_available: boolean;
  rclone_remotes: string[];
  gdrive_oauth_configured: boolean;
  counts: Record<string, number>;
  reclaimable_bytes: number;
}

interface ReconRecord {
  id: string;
  remote_name: string;
  asset_id: string | null;
  state: Exclude<SyncState, "ALL">;
  filename: string;
  local_path: string | null;
  remote_path: string | null;
  local_size_bytes: number | null;
  remote_size_bytes: number | null;
  safe_to_offload: boolean;
  offloaded_quarantine_path: string | null;
  reason: string | null;
}

const API_BASE = "";

function formatBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let val = bytes;
  let i = 0;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

const BADGE_STYLES: Record<string, string> = {
  SYNCED_VERIFIED: "bg-emerald-500/20 text-emerald-300",
  NEEDS_UPLOAD: "bg-amber-500/20 text-amber-300",
  NEEDS_CLOUD_UPDATE: "bg-sky-500/20 text-sky-300",
  CONFLICT: "bg-rose-500/20 text-rose-300",
  REMOTE_ONLY: "bg-purple-500/20 text-purple-300",
  LOCAL_OFFLOADED: "bg-slate-700 text-slate-300",
};

export const CloudReconciliationPanel: React.FC = () => {
  const [status, setStatus] = useState<CloudStatus | null>(null);
  const [records, setRecords] = useState<ReconRecord[]>([]);
  const [remoteName, setRemoteName] = useState("gdrive");
  const [folderPath, setFolderPath] = useState("");
  const [filter, setFilter] = useState<SyncState>("ALL");
  const [syncing, setSyncing] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    try {
      const stateParam = filter === "ALL" ? "" : `&state=${filter}`;
      const [sRes, rRes] = await Promise.all([
        fetch(`${API_BASE}/api/cloud/status?remote_name=${encodeURIComponent(remoteName)}`),
        fetch(
          `${API_BASE}/api/cloud/reconciliation?remote_name=${encodeURIComponent(remoteName)}${stateParam}`
        ),
      ]);
      if (sRes.ok) {
        const sData: CloudStatus = await sRes.json();
        setStatus(sData);
        if (sData.rclone_remotes.length > 0 && !sData.rclone_remotes.includes(remoteName)) {
          setRemoteName(sData.rclone_remotes[0]);
        }
      }
      if (rRes.ok) setRecords(await rRes.json());
    } catch (err) {
      setError(`Could not reach Cloud Connector API: ${String(err)}`);
    }
  }, [filter, remoteName]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleSyncAndReconcile = async () => {
    setSyncing(true);
    setError(null);
    setNotice(null);
    try {
      const idxRes = await fetch(`${API_BASE}/api/cloud/index`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: "RCLONE_REMOTE",
          remote_name: remoteName,
          folder_path: folderPath,
        }),
      });
      if (!idxRes.ok) {
        const d = await idxRes.json().catch(() => ({}));
        throw new Error(d.detail || "Failed to index remote.");
      }

      const recRes = await fetch(`${API_BASE}/api/cloud/reconcile`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          remote_name: remoteName,
          folder_path: folderPath,
          include_local_only_roots: false,
        }),
      });
      if (!recRes.ok) {
        const d = await recRes.json().catch(() => ({}));
        throw new Error(d.detail || "Failed to reconcile inventory.");
      }
      const recData = await recRes.json();
      setNotice(
        `Reconciled against "${remoteName}". Safe to offload: ${formatBytes(recData.reclaimable_bytes)}.`
      );
      await loadData();
    } catch (err) {
      setError(String(err));
    } finally {
      setSyncing(false);
    }
  };

  const handleUpload = async (recordId: string) => {
    setBusyId(recordId);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${API_BASE}/api/cloud/upload/${recordId}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ allow_local_only_upload: false }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(data.detail || "Upload failed.");
      } else {
        setNotice(`Uploaded & checksum-verified on cloud: ${data.remote_path}`);
        await loadData();
      }
    } finally {
      setBusyId(null);
    }
  };

  const handleSafeOffload = async (recordId: string) => {
    setBusyId(recordId);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${API_BASE}/api/cloud/offload/${recordId}`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(data.detail || "Pre-offload safety gate blocked removal.");
      } else {
        setNotice(
          `Verified cloud checksum & moved local copy to quarantine (${formatBytes(data.reclaimed_bytes)}).`
        );
        await loadData();
      }
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-5 text-slate-100 shadow-lg">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
        <div>
          <h2 className="text-lg font-semibold text-white">
            Cloud Reconciliation &amp; Safe Offload
          </h2>
          <p className="text-xs text-slate-400">
            Compare physical drives against Google Drive / rclone checksums before offloading. Private local_only roots are excluded by default.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            value={remoteName}
            onChange={(e) => setRemoteName(e.target.value)}
            placeholder="Remote (e.g. gdrive)"
            className="w-36 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
          />
          <input
            value={folderPath}
            onChange={(e) => setFolderPath(e.target.value)}
            placeholder="Subfolder (optional)"
            className="w-40 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
          />
          <button
            onClick={handleSyncAndReconcile}
            disabled={syncing}
            className="rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {syncing ? "Reconciling..." : "Sync & Reconcile"}
          </button>
        </div>
      </div>

      {status && (
        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div className="rounded-lg border border-emerald-800/50 bg-emerald-950/30 p-3">
            <div className="text-[11px] text-emerald-300">Synced &amp; Safe to Offload</div>
            <div className="mt-1 text-lg font-bold text-white">
              {status.counts.SYNCED_VERIFIED || 0}
            </div>
            <div className="text-[11px] text-slate-400">
              {formatBytes(status.reclaimable_bytes)} reclaimable
            </div>
          </div>
          <div className="rounded-lg border border-amber-800/50 bg-amber-950/30 p-3">
            <div className="text-[11px] text-amber-300">Needs Upload</div>
            <div className="mt-1 text-lg font-bold text-white">
              {status.counts.NEEDS_UPLOAD || 0}
            </div>
            <div className="text-[11px] text-slate-400">Local drive only</div>
          </div>
          <div className="rounded-lg border border-sky-800/50 bg-sky-950/30 p-3">
            <div className="text-[11px] text-sky-300">Needs Cloud Update</div>
            <div className="mt-1 text-lg font-bold text-white">
              {status.counts.NEEDS_CLOUD_UPDATE || 0}
            </div>
            <div className="text-[11px] text-slate-400">Local copy newer</div>
          </div>
          <div className="rounded-lg border border-purple-800/50 bg-purple-950/30 p-3">
            <div className="text-[11px] text-purple-300">Cloud Only</div>
            <div className="mt-1 text-lg font-bold text-white">
              {status.counts.REMOTE_ONLY || 0}
            </div>
            <div className="text-[11px] text-slate-400">Zero local disk used</div>
          </div>
        </div>
      )}

      {notice && (
        <div className="mt-3 rounded-lg border border-emerald-700/60 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-300">
          {notice}
        </div>
      )}
      {error && (
        <div className="mt-3 rounded-lg border border-rose-700/60 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-1.5 text-xs">
        {(
          [
            "ALL",
            "SYNCED_VERIFIED",
            "NEEDS_UPLOAD",
            "NEEDS_CLOUD_UPDATE",
            "CONFLICT",
            "REMOTE_ONLY",
          ] as SyncState[]
        ).map((tab) => (
          <button
            key={tab}
            onClick={() => setFilter(tab)}
            className={`rounded-md px-2.5 py-1 font-medium ${
              filter === tab
                ? "bg-indigo-600 text-white"
                : "bg-slate-800 text-slate-300 hover:bg-slate-700"
            }`}
          >
            {tab.replace(/_/g, " ")}
          </button>
        ))}
      </div>

      <div className="mt-3 space-y-2">
        {records.length === 0 ? (
          <p className="py-6 text-center text-xs text-slate-500">
            No reconciliation records for this filter yet. Click Sync &amp; Reconcile to compare your drives against the cloud.
          </p>
        ) : (
          records.map((rec) => (
            <div
              key={rec.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate font-medium text-slate-100">{rec.filename}</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                      BADGE_STYLES[rec.state] || "bg-slate-800 text-slate-300"
                    }`}
                  >
                    {rec.state}
                  </span>
                </div>
                <div className="mt-0.5 truncate text-slate-400">
                  {rec.local_path || rec.remote_path} •{" "}
                  {formatBytes(rec.local_size_bytes ?? rec.remote_size_bytes)}
                </div>
              </div>
              <div className="flex gap-2">
                {(rec.state === "NEEDS_UPLOAD" || rec.state === "NEEDS_CLOUD_UPDATE") && (
                  <button
                    onClick={() => handleUpload(rec.id)}
                    disabled={busyId === rec.id}
                    className="rounded-md bg-sky-600 px-2.5 py-1 font-medium text-white hover:bg-sky-500 disabled:opacity-40"
                  >
                    {busyId === rec.id ? "Uploading..." : "Upload & Verify"}
                  </button>
                )}
                {rec.state === "SYNCED_VERIFIED" && rec.safe_to_offload && (
                  <button
                    onClick={() => handleSafeOffload(rec.id)}
                    disabled={busyId === rec.id}
                    className="rounded-md bg-emerald-700 px-2.5 py-1 font-medium text-white hover:bg-emerald-600 disabled:opacity-40"
                  >
                    {busyId === rec.id ? "Verifying..." : "Safe Offload"}
                  </button>
                )}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
};

export default CloudReconciliationPanel;
