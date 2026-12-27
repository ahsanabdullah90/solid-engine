import React, { useEffect, useState } from "react";
import { HardDrive, RefreshCw, Snowflake, Trash2 } from "lucide-react";
import { formatBytes } from "../api/client";

interface Bucket {
  id?: string;
  name?: string;
  ext?: string;
  file_count: number;
  total_bytes: number;
}

interface ColdFile {
  asset_id: string;
  filename: string;
  full_path: string;
  size_bytes: number;
  modified_at: string | null;
}

interface QuarantineItem {
  asset_id: string;
  filename: string;
  quarantine_path: string;
  size_bytes: number;
  age_days: number;
  is_expired: boolean;
}

export default function StorageQuarantinePanel() {
  const [analytics, setAnalytics] = useState<{
    by_project: Bucket[];
    by_category: Bucket[];
    by_extension: Bucket[];
    cold_files: ColdFile[];
  } | null>(null);
  const [queue, setQueue] = useState<{
    retention_days: number;
    total_bytes: number;
    expired_bytes: number;
    items: QuarantineItem[];
  } | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [confirmText, setConfirmText] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [preview, setPreview] = useState<{
    items: Array<{
      asset_id: string;
      filename?: string;
      size_bytes?: number;
      only_copy_warning: string | null;
      blocked?: string;
    }>;
    purgeable_count: number;
    purgeable_bytes: number;
    only_copy_count: number;
  } | null>(null);

  useEffect(() => {
    if (selected.length === 0) {
      setPreview(null);
      return;
    }
    fetch("/api/quarantine/purge-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ asset_ids: selected }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => setPreview(data))
      .catch(() => setPreview(null));
  }, [selected]);

  const loadAll = async () => {
    const [aRes, qRes] = await Promise.all([
      fetch("/api/analytics/storage"),
      fetch("/api/quarantine/queue?retention_days=30"),
    ]);
    if (aRes.ok) setAnalytics(await aRes.json());
    if (qRes.ok) setQueue(await qRes.json());
  };

  useEffect(() => {
    loadAll();
  }, []);

  const toggleSelect = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const handlePurge = async () => {
    if (selected.length === 0 || confirmText !== "PERMANENTLY_PURGE") return;
    // Only files whose warning is on the screen now count as seen.
    const acknowledged = (preview?.items ?? [])
      .filter((i) => i.only_copy_warning && selected.includes(i.asset_id))
      .map((i) => i.asset_id);
    const res = await fetch("/api/quarantine/purge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        asset_ids: selected,
        confirm_phrase: confirmText,
        acknowledged_ids: acknowledged,
      }),
    });
    const data = await res.json();
    if (res.ok) {
      const missing = data.missing?.length ?? 0;
      const left: Array<{ asset_id: string; reason: string }> = data.skipped ?? [];
      const names = new Map(queue?.items.map((i) => [i.asset_id, i.filename]));
      setNotice(
        `Permanently purged ${data.purged.length} file(s), freeing ${formatBytes(data.freed_bytes)}.` +
          (missing ? ` ${missing} file(s) were already gone and are logged as missing.` : "") +
          left
            .map((s) => ` Left ${names.get(s.asset_id) ?? "a file"}: ${s.reason.replace(/_/g, " ")}`)
            .join("")
      );
      // What was left stays selected, so its warning is shown before it can be deleted.
      setSelected(left.map((s) => s.asset_id));
      setConfirmText("");
      await loadAll();
    } else {
      setNotice(data.detail || "Purge failed.");
    }
  };

  const maxProjBytes = Math.max(1, ...(analytics?.by_project.map((b) => b.total_bytes) || [1]));

  return (
    <div className="space-y-6">
      {notice && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
          {notice}
        </div>
      )}

      {/* Storage Breakdown */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="flex items-center gap-2 font-medium text-white">
              <HardDrive className="h-4 w-4 text-sky-400" /> Storage by Project
            </h2>
            <button onClick={loadAll} className="text-xs text-slate-400 hover:text-white">
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="space-y-2.5 text-xs">
            {analytics?.by_project.map((p) => (
              <div key={p.id}>
                <div className="flex justify-between text-slate-300">
                  <span>{p.name} ({p.file_count} files)</span>
                  <span>{formatBytes(p.total_bytes)}</span>
                </div>
                <div className="mt-1 h-2 overflow-hidden rounded-full bg-slate-800">
                  <div
                    className="h-full bg-sky-500"
                    style={{ width: `${Math.max(4, Math.round((p.total_bytes / maxProjBytes) * 100))}%` }}
                  />
                </div>
              </div>
            ))}
            {analytics && analytics.by_project.length === 0 && (
              <p className="text-slate-500">No linked project storage yet.</p>
            )}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <h2 className="mb-3 flex items-center gap-2 font-medium text-white">
            <Snowflake className="h-4 w-4 text-cyan-400" /> Largest Cold Files (90+ Days Unmodified)
          </h2>
          <div className="max-h-56 space-y-2 overflow-y-auto text-xs">
            {analytics?.cold_files.slice(0, 8).map((f) => (
              <div key={f.asset_id} className="flex items-center justify-between rounded-sm bg-slate-950/60 px-3 py-2">
                <div className="min-w-0 pr-2">
                  <div className="truncate font-medium text-slate-200">{f.filename}</div>
                  <div className="truncate text-[11px] text-slate-500">{f.full_path}</div>
                </div>
                <span className="shrink-0 text-slate-300">{formatBytes(f.size_bytes)}</span>
              </div>
            ))}
            {analytics && analytics.cold_files.length === 0 && (
              <p className="text-slate-500">No cold files older than 90 days.</p>
            )}
          </div>
        </div>
      </div>

      {/* Quarantine Expiry Review Queue */}
      <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="flex items-center gap-2 font-medium text-white">
              <Trash2 className="h-4 w-4 text-rose-400" /> Quarantine Expiry Queue
            </h2>
            <p className="text-xs text-slate-400">
              Total in vault: {formatBytes(queue?.total_bytes ?? 0)} · Expired ({queue?.retention_days ?? 30}d+): {formatBytes(queue?.expired_bytes ?? 0)}
            </p>
          </div>
        </div>

        {queue && queue.items.length > 0 ? (
          <>
            <div className="max-h-60 divide-y divide-slate-800 overflow-y-auto text-xs">
              {queue.items.map((item) => (
                <label key={item.asset_id} className="flex cursor-pointer items-center justify-between py-2">
                  <div className="flex items-center gap-2.5">
                    <input
                      type="checkbox"
                      checked={selected.includes(item.asset_id)}
                      onChange={() => toggleSelect(item.asset_id)}
                    />
                    <span className="font-medium text-slate-200">{item.filename}</span>
                    {item.is_expired && (
                      <span className="rounded-sm bg-rose-500/20 px-1.5 py-0.5 text-[11px] text-rose-300">
                        Expired ({item.age_days}d)
                      </span>
                    )}
                  </div>
                  <span className="text-slate-400">{formatBytes(item.size_bytes)}</span>
                </label>
              ))}
            </div>

            {selected.length > 0 && preview && (
              <div className="mt-4 rounded-lg border border-amber-400/40 bg-amber-500/10 p-3 text-xs text-amber-100">
                <p>
                  {preview.purgeable_count} file(s) can be deleted for good ({formatBytes(preview.purgeable_bytes)}).
                  Nothing is deleted until you confirm below.
                </p>
                {preview.only_copy_count > 0 && (
                  <p className="mt-1 font-semibold text-rose-300">
                    {preview.only_copy_count} of them may be the only copy left.
                  </p>
                )}
                <ul className="mt-2 space-y-1">
                  {preview.items
                    .filter((i) => i.only_copy_warning || i.blocked)
                    .map((i) => (
                      <li key={i.asset_id} className={i.blocked ? "text-slate-400" : "text-rose-200"}>
                        {i.filename ?? "File"}:{" "}
                        {i.blocked
                          ? `left out (${i.blocked.replace(/_/g, " ")})`
                          : i.only_copy_warning}
                      </li>
                    ))}
                </ul>
              </div>
            )}

            {selected.length > 0 && (
              <div className="mt-4 flex flex-wrap items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs">
                <span className="text-rose-200">
                  Type <code>PERMANENTLY_PURGE</code> to permanently delete {selected.length} quarantined file(s):
                </span>
                <input
                  value={confirmText}
                  onChange={(e) => setConfirmText(e.target.value)}
                  placeholder="PERMANENTLY_PURGE"
                  className="rounded-sm border border-rose-500/50 bg-slate-950 px-2.5 py-1 text-white"
                />
                <button
                  disabled={confirmText !== "PERMANENTLY_PURGE"}
                  onClick={handlePurge}
                  className="rounded-lg bg-rose-600 px-3 py-1 font-medium text-white hover:bg-rose-500 disabled:opacity-40"
                >
                  Purge Permanently
                </button>
              </div>
            )}
          </>
        ) : (
          <p className="text-xs text-slate-500">Quarantine vault is currently empty.</p>
        )}
      </div>
    </div>
  );
}
