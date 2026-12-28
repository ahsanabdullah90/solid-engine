import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, BarChart3, DatabaseBackup, HardDrive, Pause, Play } from "lucide-react";
import {
  BarController,
  BarElement,
  CategoryScale,
  Chart,
  LinearScale,
  Tooltip,
} from "chart.js";
import {
  api,
  AppTab,
  BackupSchedule,
  BackupSnapshot,
  errorMessage,
  formatBytes,
  IngestionDay,
  StorageVolume,
  WatcherStatus,
} from "../api/client";
import type { LiveEvent } from "./LiveToastFeed";
import { useModules } from "./useModules";

Chart.register(BarController, BarElement, CategoryScale, LinearScale, Tooltip);

function IngestionChart({ days }: { days: IngestionDay[] }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || days.length === 0 || !canvas.getContext?.("2d")) return;
    const chart = new Chart(canvas, {
      type: "bar",
      data: {
        labels: days.map((d) => new Date(`${d.date}T00:00:00`).toLocaleDateString([], { weekday: "short" })),
        datasets: [
          {
            data: days.map((d) => d.files),
            backgroundColor: "rgba(139, 92, 246, 0.75)",
            hoverBackgroundColor: "rgba(45, 212, 191, 0.9)",
            borderRadius: 4,
            maxBarThickness: 28,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: (ctx) => `${ctx.parsed.y} files · ${formatBytes(days[ctx.dataIndex]?.bytes ?? 0)}`,
            },
          },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: "#94a3b8", font: { size: 10 } } },
          y: {
            beginAtZero: true,
            grid: { color: "rgba(255,255,255,0.05)" },
            ticks: { color: "#64748b", font: { size: 10 }, precision: 0 },
          },
        },
      },
    });
    return () => chart.destroy();
  }, [days]);

  return <canvas ref={canvasRef} aria-label="Files indexed per day, last 7 days" role="img" />;
}

export default function SystemOverviewCards({
  events,
  onNavigate,
}: {
  events: LiveEvent[];
  onNavigate?: (tab: AppTab) => void;
}) {
  const [drives, setDrives] = useState<StorageVolume[]>([]);
  const [days, setDays] = useState<IngestionDay[]>([]);
  const [schedules, setSchedules] = useState<BackupSchedule[]>([]);
  const [snapshots, setSnapshots] = useState<BackupSnapshot[]>([]);
  const [watcher, setWatcher] = useState<WatcherStatus | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const modules = useModules();
  const backupsOn = modules.isOn("backups");

  const load = useCallback(async () => {
    const [d, i, s, sn, w] = await Promise.allSettled([
      api.listDrives(),
      api.ingestionByDay(7),
      api.backupSchedules(),
      api.backupSnapshots(),
      api.watcherStatus(),
    ]);
    if (d.status === "fulfilled") setDrives(d.value);
    if (i.status === "fulfilled") setDays(i.value);
    if (s.status === "fulfilled") setSchedules(s.value);
    if (sn.status === "fulfilled") setSnapshots(sn.value);
    if (w.status === "fulfilled") setWatcher(w.value);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const runAllBackups = async () => {
    const active = schedules.filter((s) => s.enabled && s.kind !== "RESTIC_CHECK");
    if (active.length === 0) {
      setNotice("No active backup schedules.");
      return;
    }
    setBusy("backups");
    setNotice(null);
    const results: string[] = [];
    for (const s of active) {
      try {
        const r = await api.runBackupSchedule(s.id);
        results.push(`${s.name}: ${String(r.status ?? "ok")}`);
      } catch (err) {
        results.push(`${s.name}: ${errorMessage(err)}`);
      }
    }
    setNotice(results.join(" · "));
    setBusy(null);
    await load();
  };

  const toggleWatcher = async () => {
    setBusy("watch");
    try {
      setWatcher(await api.setWatchersPaused(!watcher?.paused));
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const local = drives.filter((d) => d.kind !== "CLOUD");
  const online = local.filter((d) => d.is_online).length;
  const total = days.reduce((n, d) => n + d.files, 0);
  const lastSnap = snapshots.find((s) => s.action_type === "BACKUP_SNAPSHOT" || s.action_type === "RESTIC_SNAPSHOT");
  const lastAgeH = lastSnap ? (Date.now() - new Date(lastSnap.created_at).getTime()) / 3.6e6 : null;
  const backupTone =
    lastAgeH === null ? "text-amber-300" : lastAgeH < 36 && lastSnap?.status === "ok" ? "text-emerald-300" : "text-rose-300";

  return (
    <div className="space-y-4">
      {notice && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">{notice}</div>
      )}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
              <HardDrive className="h-4 w-4 text-emerald-400" /> Drives &amp; Online Storage
            </h3>
            <button type="button" onClick={() => onNavigate?.("drives")} className="text-xs text-indigo-300 hover:text-white">
              Open →
            </button>
          </div>
          <div className="mt-1 font-mono text-[10px] text-slate-400">
            {online}/{local.length} local drives online · {drives.length - local.length} cloud remotes
          </div>
          <div className="mt-3 space-y-2">
            {drives.slice(0, 5).map((d) => {
              const pct = d.total_bytes ? Math.min(100, Math.round(((d.used_bytes ?? 0) / d.total_bytes) * 100)) : 0;
              return (
                <div key={d.id} className="text-xs">
                  <div className="flex justify-between">
                    <span className={`truncate ${d.is_online || d.kind === "CLOUD" ? "text-slate-200" : "text-slate-500"}`}>
                      {d.label} <span className="font-mono text-[10px] text-slate-500">{d.mount_point}</span>
                    </span>
                    <span className="shrink-0 font-mono text-[10px] text-slate-400 tabular-nums">
                      {d.kind === "CLOUD" ? "cloud" : !d.is_online ? "offline" : d.total_bytes ? `${pct}%` : ""}
                    </span>
                  </div>
                  {d.total_bytes ? (
                    <div className="mt-1 h-1 overflow-hidden rounded-full bg-slate-900">
                      <div className={`h-full ${pct > 90 ? "bg-rose-400" : "bg-teal-400"}`} style={{ width: `${pct}%` }} />
                    </div>
                  ) : null}
                </div>
              );
            })}
            {drives.length === 0 && <div className="text-xs text-slate-500">No drives detected yet.</div>}
          </div>
        </div>

        <div className="surface-card rounded-2xl p-4">
          <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <BarChart3 className="h-4 w-4 text-violet-400" /> 7-Day Ingestion
          </h3>
          <div className="mt-1 font-mono text-[10px] text-slate-400">
            {total.toLocaleString()} new files · {formatBytes(days.reduce((n, d) => n + d.bytes, 0))}
          </div>
          <div className="mt-2 h-36">
            <IngestionChart days={days} />
          </div>
        </div>

        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
              <DatabaseBackup className="h-4 w-4 text-sky-400" /> Backups
            </h3>
            {backupsOn ? (
            <button
              type="button"
              disabled={busy !== null}
              onClick={runAllBackups}
              className="rounded-lg border border-sky-400/30 bg-sky-500/10 px-2.5 py-1 text-[11px] font-medium text-sky-200 hover:bg-sky-500/20 disabled:opacity-50"
            >
              {busy === "backups" ? "Running…" : "Run all backups"}
            </button>
            ) : (
              <span className="rounded-md bg-amber-500/20 px-2 py-0.5 font-mono text-[10px] text-amber-300">
                {modules.paused ? "Backups paused" : "Backups are off"}
              </span>
            )}
          </div>
          <div className={`mt-2 text-xs ${backupTone}`}>
            {lastSnap
              ? `Last backup ${new Date(lastSnap.created_at).toLocaleString()} (${lastSnap.status})`
              : "No backup recorded yet."}
          </div>
          <div className="mt-2 space-y-1 font-mono text-[10px] text-slate-400">
            {backupsOn && schedules.map((s) => (
              <div key={s.id} className="flex justify-between gap-2">
                <span className="truncate">{s.name}</span>
                <span className={s.enabled ? "text-emerald-300" : "text-slate-500"}>{s.enabled ? "ACTIVE" : "PAUSED"}</span>
              </div>
            ))}
          </div>
          <button type="button" onClick={() => onNavigate?.("backups")} className="mt-2 text-xs text-indigo-300 hover:text-white">
            Backups &amp; Restore →
          </button>
        </div>

        <div className="surface-card flex flex-col rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
              <Activity className="h-4 w-4 text-teal-400" /> Live Watchdog Stream
            </h3>
            <button
              type="button"
              disabled={busy !== null || !watcher}
              onClick={toggleWatcher}
              title={
                watcher?.paused
                  ? "Resume watching, reading and AI sorting for every folder"
                  : "Pause watching, reading and AI sorting for every folder"
              }
              className={`flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium disabled:opacity-50 ${
                watcher?.paused
                  ? "border-emerald-400/30 bg-emerald-500/10 text-emerald-200"
                  : "border-amber-400/30 bg-amber-500/10 text-amber-200"
              }`}
            >
              {watcher?.paused ? <Play className="h-3 w-3" /> : <Pause className="h-3 w-3" />}
              {watcher?.paused ? "Resume everything" : "Pause everything"}
            </button>
          </div>
          <div className="mt-1 font-mono text-[10px] text-slate-400">
            {watcher?.paused ? "Everything paused" : `${watcher?.enabled_roots ?? 0} folders watched`}
          </div>
          <div className="mt-2 max-h-40 flex-1 space-y-1 overflow-y-auto font-mono text-[10px] scrollbar-thin">
            {events.length === 0 && <div className="text-slate-500">Waiting for activity…</div>}
            {events.map((e) => (
              <div key={e.id} className="flex gap-2">
                <span className="shrink-0 text-slate-500">{new Date(e.timestamp).toLocaleTimeString()}</span>
                <span
                  className={`truncate ${
                    e.severity === "error" ? "text-rose-300" : e.severity === "warning" ? "text-amber-300" : e.severity === "success" ? "text-emerald-300" : "text-slate-300"
                  }`}
                  title={e.detail}
                >
                  {e.title}
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
