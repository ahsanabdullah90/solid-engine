import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Clock, Database, FlaskConical, Play, ShieldCheck, XCircle } from "lucide-react";
import {
  api,
  BackupSchedule,
  BackupSnapshot,
  BackupStatus,
  errorMessage,
  formatBytes,
} from "../api/client";

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const KIND_LABEL: Record<string, string> = {
  BACKUP_SNAPSHOT: "Database + project mirror",
  RESTIC_SNAPSHOT: "Restic encrypted snapshot",
  RESTIC_CHECK: "Restic integrity check",
  RESTORE_TEST: "Restore drill",
};

function describeSchedule(s: BackupSchedule): string {
  const hhmm = `${String(s.hour).padStart(2, "0")}:${String(s.minute).padStart(2, "0")} UTC`;
  if (s.cadence === "HOURLY") return `Every hour at :${String(s.minute).padStart(2, "0")}`;
  if (s.cadence === "DAILY") return `Daily at ${hhmm}`;
  return `${WEEKDAYS[s.weekday] ?? "Sun"} at ${hhmm}`;
}

export default function BackupsPage() {
  const [status, setStatus] = useState<BackupStatus | null>(null);
  const [schedules, setSchedules] = useState<BackupSchedule[]>([]);
  const [snapshots, setSnapshots] = useState<BackupSnapshot[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [st, sc, sn] = await Promise.allSettled([api.backupStatus(), api.backupSchedules(), api.backupSnapshots()]);
    if (st.status === "fulfilled") setStatus(st.value);
    if (sc.status === "fulfilled") setSchedules(sc.value);
    if (sn.status === "fulfilled") setSnapshots(sn.value);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const act = async (label: string, fn: () => Promise<string>) => {
    setBusy(label);
    setNotice(null);
    try {
      setNotice(await fn());
      await load();
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const fullBackup = schedules.find((s) => s.kind === "FULL_BACKUP");
  const lastDb = snapshots.find((s) => s.action_type === "BACKUP_SNAPSHOT");
  const lastRestic = snapshots.find((s) => s.action_type === "RESTIC_SNAPSHOT");
  const copies = [
    { label: "Primary", detail: "Live database & watched folders", ok: true },
    {
      label: "Local copy",
      detail: status?.configured_target ? `${status.configured_target}${lastDb ? ` · ${new Date(lastDb.created_at).toLocaleDateString()}` : ""}` : "BACKUP_TARGET_DIR not set",
      ok: !!status?.configured_target && !!lastDb,
    },
    {
      label: "Off-site (restic)",
      detail: status?.restic_repository_configured
        ? lastRestic
          ? `Last snapshot ${new Date(lastRestic.created_at).toLocaleDateString()}`
          : "Configured, no snapshot yet"
        : "RESTIC_REPOSITORY not set",
      ok: !!status?.restic_repository_configured && !!lastRestic,
    },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-400">3 copies, 2 kinds of storage, 1 off-site. Restore drills never touch live data.</p>
        <button
          type="button"
          disabled={busy !== null || !fullBackup}
          onClick={() =>
            fullBackup &&
            act("full", async () => {
              const r = await api.runBackupSchedule(fullBackup.id);
              return `Full snapshot finished: ${String(r.status ?? "ok")}${r.reason ? ` (${String(r.reason)})` : ""}.`;
            })
          }
          className="flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-3.5 py-2 text-xs font-semibold text-white ring-1 ring-white/15 hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50"
        >
          <Database className="h-3.5 w-3.5" /> {busy === "full" ? "Running snapshot…" : "Run Full Snapshot"}
        </button>
      </div>

      {notice && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">{notice}</div>
      )}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {copies.map((c, i) => (
          <div key={c.label} className="surface-card rounded-2xl p-4">
            <div className="flex items-center justify-between">
              <span className="font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-500">Copy {i + 1}</span>
              {c.ok ? <CheckCircle2 className="h-4 w-4 text-emerald-400" /> : <XCircle className="h-4 w-4 text-amber-400" />}
            </div>
            <div className="mt-1 font-display text-sm font-bold text-white">{c.label}</div>
            <div className="truncate font-mono text-[10px] text-slate-400">{c.detail}</div>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.4fr_1fr]">
        <div className="surface-card rounded-2xl p-4">
          <h3 className="font-display text-sm font-bold text-white">Verified Snapshot History</h3>
          {snapshots.length === 0 ? (
            <div className="mt-3 text-xs text-slate-400">No snapshots recorded yet.</div>
          ) : (
            <div className="mt-3 space-y-1.5">
              {snapshots.map((s) => {
                const canTest = s.action_type === "BACKUP_SNAPSHOT" || s.action_type === "RESTIC_SNAPSHOT";
                const rt = s.restore_test;
                return (
                  <div key={s.id} className="surface-inset flex flex-wrap items-center justify-between gap-2 rounded-xl p-2.5 text-xs">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="font-medium text-white">{KIND_LABEL[s.action_type] ?? s.action_type}</span>
                        <span
                          className={`rounded px-1.5 font-mono text-[9px] font-bold ${
                            s.status === "ok" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"
                          }`}
                        >
                          {s.status.toUpperCase()}
                        </span>
                        {rt && (
                          <span className={`font-mono text-[10px] ${rt.passed ? "text-emerald-300" : "text-rose-300"}`}>
                            restore test {rt.passed ? "passed" : "failed"}
                          </span>
                        )}
                      </div>
                      <div className="truncate font-mono text-[10px] text-slate-400">
                        {new Date(s.created_at).toLocaleString()}
                        {s.size_bytes ? ` · ${formatBytes(s.size_bytes)}` : ""}
                        {s.sha256 ? ` · sha256 ${s.sha256.slice(0, 12)}…` : ""}
                        {s.snapshot_id ? ` · ${s.snapshot_id.slice(0, 8)}` : ""}
                      </div>
                      {rt && !rt.passed && (
                        <div className="mt-0.5 font-mono text-[10px] text-rose-300">
                          {rt.checks.filter((c) => !c.ok).map((c) => c.detail).join(" · ")}
                        </div>
                      )}
                    </div>
                    {canTest && (
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() =>
                          act(`rt-${s.id}`, async () => {
                            const r = await api.restoreTest(s.id);
                            return r.passed ? "Restore drill passed: the backup is readable and intact." : "Restore drill found problems (see the snapshot).";
                          })
                        }
                        className="flex shrink-0 items-center gap-1 rounded-lg border border-sky-400/30 bg-sky-500/10 px-2.5 py-1 text-[11px] font-medium text-sky-200 hover:bg-sky-500/20 disabled:opacity-50"
                      >
                        <FlaskConical className="h-3 w-3" /> {busy === `rt-${s.id}` ? "Testing…" : "Test Restore"}
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="surface-card rounded-2xl p-4">
          <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <Clock className="h-4 w-4 text-indigo-400" /> Automated Schedules
          </h3>
          <div className="mt-3 space-y-2">
            {schedules.map((s) => (
              <div key={s.id} className="surface-inset rounded-xl p-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-white">{s.name}</span>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() =>
                      act(`toggle-${s.id}`, async () => {
                        const r = await api.updateBackupSchedule(s.id, { enabled: !s.enabled });
                        return `${r.name} ${r.enabled ? "activated" : "paused"}.`;
                      })
                    }
                    className={`rounded-md px-2 py-0.5 font-mono text-[10px] font-bold disabled:opacity-50 ${
                      s.enabled ? "bg-emerald-500/15 text-emerald-300" : "bg-white/[0.06] text-slate-400"
                    }`}
                  >
                    {s.enabled ? "ACTIVE" : "PAUSED"}
                  </button>
                </div>
                <div className="mt-1 flex items-center justify-between font-mono text-[10px] text-slate-400">
                  <span>{describeSchedule(s)}</span>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() =>
                      act(`run-${s.id}`, async () => {
                        const r = await api.runBackupSchedule(s.id);
                        return `${s.name}: ${String(r.status ?? "ok")}${r.reason ? ` (${String(r.reason)})` : ""}.`;
                      })
                    }
                    className="flex items-center gap-1 text-indigo-300 hover:text-white disabled:opacity-50"
                  >
                    <Play className="h-3 w-3" /> Run now
                  </button>
                </div>
                <div className="font-mono text-[10px] text-slate-500">
                  {s.last_run_at ? `Last: ${new Date(s.last_run_at).toLocaleString()} (${s.last_status ?? "?"})` : "Not run yet"}
                  {s.next_run_at ? ` · Next: ${new Date(s.next_run_at).toLocaleString()}` : ""}
                </div>
              </div>
            ))}
          </div>
          <div className="mt-3 flex items-center gap-1.5 font-mono text-[10px] text-slate-500">
            <ShieldCheck className="h-3 w-3" />
            Tools: {Object.entries(status?.available_tools ?? {}).filter(([, ok]) => ok).map(([k]) => k).join(", ") || "none detected"}
          </div>
        </div>
      </div>
    </div>
  );
}
