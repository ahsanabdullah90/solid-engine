import React, { useState } from "react";
import PathText from "./PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { HardDrive, RefreshCw, Snowflake, Trash2 } from "lucide-react";
import { api, errorMessage, formatBytes } from "../api/client";
import { filesMoved } from "../api/liveEvents";

/** The queue and the storage view start with the "quarantine" group (api/liveEvents.ts). */
const GROUP = ["quarantine"] as const;
// The warnings are a check on demand, outside the live groups: it is made when the selection
// changes and after a purge. A scan's events would repeat its cloud checks all the time.
const PREVIEW = ["purge-preview"] as const;
const PHRASE = "PERMANENTLY_PURGE";

export default function StorageQuarantinePanel() {
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<string[]>([]);
  const [confirmText, setConfirmText] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [purging, setPurging] = useState(false);

  // gcTime 0: nothing kept from an earlier visit is shown as the current state.
  const analyticsQuery = useQuery({ queryKey: [...GROUP, "analytics"], queryFn: api.storageAnalytics, gcTime: 0 });
  const queueQuery = useQuery({ queryKey: [...GROUP, "queue"], queryFn: api.quarantineQueue, gcTime: 0 });
  const analytics = analyticsQuery.data;
  const queue = queueQuery.data;
  // A file that has left the queue is no longer selected.
  const chosen = selected.filter((id) => queue?.items.some((i) => i.asset_id === id));

  const previewQuery = useQuery({
    queryKey: [...PREVIEW, chosen],
    queryFn: () => api.purgePreview(chosen),
    enabled: chosen.length > 0,
    gcTime: 0,
  });
  const preview = previewQuery.data;
  // Only warnings just loaded for this selection count, and only they allow a purge.
  const checked = !previewQuery.isFetching && !previewQuery.isError ? preview : undefined;

  const failure = queueQuery.error ?? analyticsQuery.error;
  const mayBeOld = queueQuery.isRefetchError || analyticsQuery.isRefetchError;

  const lookAgain = async () => {
    await queryClient.invalidateQueries({ queryKey: GROUP });
    await queryClient.invalidateQueries({ queryKey: PREVIEW });
  };

  const toggleSelect = (id: string) => {
    setConfirmText(""); // the phrase was typed for the files selected then
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const handlePurge = async () => {
    if (chosen.length === 0 || confirmText !== PHRASE || !checked) return;
    // Only files whose warning is on the screen now count as seen.
    const warned = checked.items.filter((i) => i.only_copy_warning && chosen.includes(i.asset_id));
    const acknowledged = warned.map((i) => i.asset_id);
    const seen = Object.fromEntries(warned.flatMap((i) => (i.seen ? [[i.asset_id, i.seen]] : [])));
    const names = new Map(queue?.items.map((i) => [i.asset_id, i.filename]));
    setPurging(true);
    try {
      const data = await api.purgeQuarantined(chosen, acknowledged, confirmText, seen);
      const missing = data.missing.length;
      setNotice(
        `Permanently purged ${data.purged.length} file(s), freeing ${formatBytes(data.freed_bytes)}.` +
          (missing ? ` ${missing} file(s) were already gone and are logged as missing.` : "") +
          data.skipped
            .map((s) => ` Left ${names.get(s.asset_id) ?? "a file"}: ${s.reason.replace(/_/g, " ")}`)
            .join("")
      );
      // What was left stays selected, so its warning is shown before it can be deleted.
      setSelected(data.skipped.map((s) => s.asset_id));
      setConfirmText("");
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      void filesMoved(queryClient, ["quarantine"]); // the files are gone from the other lists too
      await lookAgain(); // before the button can be used again
      setPurging(false);
    }
  };

  const maxProjBytes = Math.max(1, ...(analytics?.by_project.map((b) => b.total_bytes) || [1]));

  return (
    <div className="space-y-6">
      {mayBeOld && (
        <div role="alert" className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
          Could not refresh ({errorMessage(failure)}). What you see may be old.
        </div>
      )}
      {(notice ?? (!mayBeOld && failure)) && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
          {notice ?? errorMessage(failure)}
        </div>
      )}

      {/* Storage Breakdown */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="flex items-center gap-2 font-medium text-white">
              <HardDrive className="h-4 w-4 text-sky-400" /> Storage by Project
            </h2>
            <button onClick={lookAgain} className="text-xs text-slate-400 hover:text-white">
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
                  <div className="truncate font-medium text-slate-200"><PathText value={f.filename} /></div>
                  <div className="truncate text-[11px] text-slate-500"><PathText value={f.full_path} /></div>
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
                      checked={chosen.includes(item.asset_id)}
                      onChange={() => toggleSelect(item.asset_id)}
                    />
                    <span className="font-medium text-slate-200"><PathText value={item.filename} /></span>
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

            {chosen.length > 0 && preview && (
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
                        <PathText value={i.filename ?? "File"} />:{" "}
                        {i.blocked
                          ? `left out (${i.blocked.replace(/_/g, " ")})`
                          : i.only_copy_warning}
                      </li>
                    ))}
                </ul>
              </div>
            )}

            {chosen.length > 0 && previewQuery.isError && (
              <p className="mt-4 text-xs text-rose-300">
                Could not check these files, so nothing can be purged: {errorMessage(previewQuery.error)}
              </p>
            )}

            {chosen.length > 0 && (
              <div className="mt-4 flex flex-wrap items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs">
                <span className="text-rose-200">
                  Type <code>PERMANENTLY_PURGE</code> to permanently delete {chosen.length} quarantined file(s):
                </span>
                <input
                  value={confirmText}
                  onChange={(e) => setConfirmText(e.target.value)}
                  placeholder="PERMANENTLY_PURGE"
                  className="rounded-sm border border-rose-500/50 bg-slate-950 px-2.5 py-1 text-white"
                />
                <button
                  disabled={confirmText !== PHRASE || !checked || mayBeOld || purging}
                  onClick={handlePurge}
                  className="rounded-lg bg-rose-600 px-3 py-1 font-medium text-white hover:bg-rose-500 disabled:opacity-40"
                >
                  Purge Permanently
                </button>
              </div>
            )}
          </>
        ) : (
          queue && <p className="text-xs text-slate-500">Quarantine vault is currently empty.</p>
        )}
      </div>
    </div>
  );
}
