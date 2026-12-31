import { useEffect, useState } from "react";
import PathText from "../components/PathText";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Cloud, HardDrive, Plug, RefreshCw, ShieldCheck, Usb } from "lucide-react";
import {
  api,
  AppTab,
  errorMessage,
  formatBytes,
  StorageVolume,
  StorageVolumeDetail,
} from "../api/client";
import { useModules } from "../components/useModules";
import FileMap from "../components/FileMap";

function kindIcon(kind: StorageVolume["kind"]) {
  if (kind === "CLOUD") return <Cloud className="h-4 w-4 text-sky-400" />;
  if (kind === "REMOVABLE") return <Usb className="h-4 w-4 text-amber-400" />;
  return <HardDrive className="h-4 w-4 text-emerald-400" />;
}

function statusTag(v: StorageVolume) {
  if (v.kind === "CLOUD") return ["CLOUD", "bg-sky-500/15 text-sky-300"];
  return v.is_online ? ["ONLINE", "bg-emerald-500/15 text-emerald-300"] : ["OFFLINE", "bg-rose-500/15 text-rose-300"];
}

function ago(iso: string | null | undefined): string {
  if (!iso) return "never";
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  if (mins < 60 * 48) return `${Math.round(mins / 60)}h ago`;
  return `${Math.round(mins / 1440)}d ago`;
}

/** Every query for this screen starts with the "drives" group (api/liveEvents.ts). */
const LIST = ["drives", "list"] as const;
const DETAILS = ["drives", "detail"] as const;

export default function DrivesPage({ onNavigate }: { onNavigate?: (tab: AppTab) => void }) {
  const cloudOn = useModules().isOn("cloud-storage");
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const list = useQuery({ queryKey: LIST, queryFn: () => api.listDrives(false) });
  const volumes: StorageVolume[] = list.data ?? [];
  const shown = useQuery({
    queryKey: [...DETAILS, selectedId],
    queryFn: () => api.driveDetail(selectedId!),
    enabled: selectedId !== null,
    placeholderData: keepPreviousData, // the last drive stays until the chosen one has arrived
  });
  const detail = shown.data ?? null;

  const firstId = volumes[0]?.id;
  useEffect(() => {
    if (firstId) setSelectedId((cur) => cur ?? firstId);
  }, [firstId]);

  const failure = list.error ?? shown.error;
  const mayBeOld = list.isRefetchError || shown.isRefetchError;

  /** False when the drives could not be asked: the query holds the error and the boxes show it. */
  const lookAgain = async () => {
    await queryClient.cancelQueries({ queryKey: LIST });
    try {
      await queryClient.fetchQuery({ queryKey: LIST, queryFn: () => api.listDrives(true), staleTime: 0 });
    } catch {
      return false;
    }
    await queryClient.invalidateQueries({ queryKey: DETAILS });
    return true;
  };

  /** Runs an action, if any, and looks at the drives again before a button can be used. */
  const act = async (label: string, fn?: () => Promise<string>) => {
    setBusy(label);
    setNotice(null);
    try {
      if (fn) setNotice(await fn()); // the action's message stays, whatever the look after it says
      const looked = await lookAgain();
      if (!fn && looked) setNotice("Drive list refreshed.");
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };
  // While another drive is loading, the one still shown must not be acted on.
  const locked = busy !== null || shown.isPlaceholderData;

  const v = detail;
  const used = v?.used_bytes ?? 0;
  const total = v?.total_bytes ?? 0;
  const pct = total > 0 ? Math.min(100, Math.round((used / total) * 100)) : 0;
  const verify = v?.last_verify ?? {};
  const lastIndexed = v?.roots
    .map((r) => r.last_reconciled_at)
    .filter((x): x is string => !!x)
    .sort()
    .pop();

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-400">
          Every drive and cloud remote Solid Engine knows about. Offline drives keep their index.
        </p>
        <button
          type="button"
          disabled={busy !== null}
          onClick={() => act("refresh")}
          className="flex items-center gap-2 rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/8 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${busy === "refresh" ? "animate-spin" : ""}`} /> Rescan Drives
        </button>
      </div>

      {mayBeOld && (
        <div role="alert" className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
          Could not refresh ({errorMessage(failure)}). What you see may be old.
        </div>
      )}
      {(notice ?? (!mayBeOld && failure)) && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">
          {notice ?? errorMessage(failure)}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[300px_1fr]">
        <div className="surface-card space-y-1.5 rounded-2xl p-3">
          <div className="px-1 pb-1 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-500">
            Drives ({volumes.length})
          </div>
          {volumes.length === 0 && <div className="px-1 py-4 text-xs text-slate-400">No drives detected yet.</div>}
          {volumes.map((vol) => {
            const [tag, tagCls] = statusTag(vol);
            return (
              <button
                key={vol.id}
                type="button"
                onClick={() => setSelectedId(vol.id)}
                className={`flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left text-xs transition hover:bg-white/5 ${
                  selectedId === vol.id ? "bg-white/6 ring-1 ring-indigo-500/40" : ""
                }`}
              >
                <span className="flex min-w-0 items-center gap-2">
                  {kindIcon(vol.kind)}
                  <span className="min-w-0">
                    <span className="block truncate font-medium text-white">{vol.label}</span>
                    <span className="block truncate font-mono text-[10px] text-slate-400">{vol.mount_point}</span>
                  </span>
                </span>
                <span className={`shrink-0 rounded-md px-1.5 py-0.5 font-mono text-[9px] font-bold ${tagCls}`}>{tag}</span>
              </button>
            );
          })}
        </div>

        {v ? (
          <div className="space-y-4">
            <div className="surface-card rounded-2xl p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <div className="flex items-center gap-2">
                    {kindIcon(v.kind)}
                    <h2 className="font-display text-lg font-bold text-white">{v.label}</h2>
                    <span className={`rounded-md px-1.5 py-0.5 font-mono text-[9px] font-bold ${statusTag(v)[1]}`}>
                      {statusTag(v)[0]}
                    </span>
                  </div>
                  <div className="mt-0.5 font-mono text-[11px] text-slate-400">
                    {v.mount_point} · {v.fs_type ?? "unknown fs"} · seen {ago(v.last_seen_at)}
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  {v.kind !== "CLOUD" && v.is_online && (
                    <button
                      type="button"
                      disabled={locked}
                      onClick={() =>
                        act("verify", async () => {
                          const r = await api.verifyDrive(v.id);
                          return r.status === "queued"
                            ? "Integrity check queued. Results appear here when it finishes."
                            : "Integrity check started.";
                        })
                      }
                      className="flex items-center gap-1.5 rounded-xl border border-emerald-400/30 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-50"
                    >
                      <ShieldCheck className="h-3.5 w-3.5" /> Check file contents
                    </button>
                  )}
                  {v.kind === "REMOVABLE" && v.is_online && (
                    <button
                      type="button"
                      disabled={locked}
                      onClick={() => {
                        if (!window.confirm(`Pause watching and safely eject ${v.label}?`)) return;
                        act("eject", async () => (await api.ejectDrive(v.id)).message);
                      }}
                      className="flex items-center gap-1.5 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-50"
                    >
                      <Usb className="h-3.5 w-3.5" /> Safe Eject
                    </button>
                  )}
                  {/* A refused eject, or a drive plugged back in, leaves folders paused on a connected drive. */}
                  {v.kind !== "CLOUD" && (!v.is_online || v.paused_root_ids.length > 0) && (
                    <button
                      type="button"
                      disabled={locked}
                      onClick={() => act("mount", async () => (await api.reconnectDrive(v.id)).message)}
                      className="flex items-center gap-1.5 rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-3 py-1.5 text-xs font-medium text-indigo-200 hover:bg-indigo-500/20 disabled:opacity-50"
                    >
                      <Plug className="h-3.5 w-3.5" /> {v.is_online ? "Resume watching" : "Mount / Reconnect"}
                    </button>
                  )}
                </div>
              </div>

              <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="surface-inset rounded-xl p-3">
                  <div className="font-mono text-[10px] uppercase text-slate-500">Used</div>
                  <div className="mt-1 font-display text-lg font-bold text-white tabular-nums">
                    {total ? formatBytes(used) : "—"}
                  </div>
                  <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-900">
                    <div className="h-full bg-linear-to-r/srgb from-teal-400 to-violet-500" style={{ width: `${pct}%` }} />
                  </div>
                </div>
                <div className="surface-inset rounded-xl p-3">
                  <div className="font-mono text-[10px] uppercase text-slate-500">Free</div>
                  <div className="mt-1 font-display text-lg font-bold text-white tabular-nums">
                    {total ? formatBytes(Math.max(0, total - used)) : "—"}
                  </div>
                  <div className="font-mono text-[10px] text-slate-400">{total ? `${100 - pct}% of ${formatBytes(total)}` : ""}</div>
                </div>
                <div className="surface-inset rounded-xl p-3">
                  <div className="font-mono text-[10px] uppercase text-slate-500">Index freshness</div>
                  <div className="mt-1 font-display text-lg font-bold text-white">{ago(lastIndexed)}</div>
                  <div className="font-mono text-[10px] text-slate-400">
                    {verify.checked_at
                      ? `Verified ${ago(verify.checked_at)}: ${verify.ok ?? 0} ok · ${verify.corrupt ?? 0} corrupt`
                      : "File contents never checked"}
                  </div>
                </div>
              </div>

              {(verify.corrupt ?? 0) > 0 && (
                <div className="mt-3 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
                  <div className="font-semibold">{verify.corrupt} file(s) changed without a new timestamp (possible bit rot):</div>
                  <ul className="mt-1 space-y-0.5 font-mono text-[10px]">
                    {(verify.corrupt_paths ?? []).slice(0, 8).map((p) => (
                      <li key={p} className="truncate">{p}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>

            <div className="surface-card rounded-2xl p-4">
              <div className="mb-2 flex items-center justify-between">
                <h3 className="font-display text-sm font-bold text-white">
                  {v.kind === "CLOUD" ? "Cloud copy" : "Watched folders and cloud copy"}
                </h3>
                {cloudOn && (
                  <button
                    type="button"
                    onClick={() => onNavigate?.("cloud")}
                    className="text-xs font-medium text-indigo-300 hover:text-white"
                  >
                    Compare with cloud →
                  </button>
                )}
              </div>
              {v.kind === "CLOUD" ? (
                <div className="space-y-1 text-xs text-slate-300">
                  <div>{v.cloud_files ?? 0} files listed on this remote.</div>
                  {Object.entries(v.parity ?? {}).map(([state, n]) => (
                    <div key={state} className="flex justify-between font-mono text-[11px]">
                      <span className="text-slate-400">{state}</span>
                      <span className="tabular-nums">{n}</span>
                    </div>
                  ))}
                </div>
              ) : v.roots.length === 0 ? (
                <div className="text-xs text-slate-400">No watched folders on this drive.</div>
              ) : (
                <div className="space-y-2">
                  {v.roots.map((r) => {
                    const parity = r.files > 0 ? Math.round((r.cloud_verified_files / r.files) * 100) : 0;
                    return (
                      <div key={r.id} className="surface-inset rounded-xl p-3 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-medium text-white">{r.name}</span>
                          <span className="shrink-0 font-mono text-[10px] text-slate-400">
                            {r.enabled ? "watching" : "paused"}
                            {r.local_only ? " · local only" : ""}
                          </span>
                        </div>
                        <div className="truncate font-mono text-[10px] text-slate-500"><PathText value={r.root_path} /></div>
                        <div className="mt-1.5 flex items-center justify-between font-mono text-[10px] text-slate-300 tabular-nums">
                          <span>
                            {r.files.toLocaleString()} files · {formatBytes(r.size_bytes)}
                          </span>
                          <span>{parity}% cloud-verified</span>
                        </div>
                        <div className="mt-1 h-1 overflow-hidden rounded-full bg-slate-900">
                          <div className="h-full bg-sky-400" style={{ width: `${parity}%` }} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="surface-card rounded-2xl p-6 text-xs text-slate-400">Select a drive to inspect it.</div>
        )}
      </div>

      <FileMap />
    </div>
  );
}
