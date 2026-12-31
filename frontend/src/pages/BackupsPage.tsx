import PathText from "../components/PathText";
import BackupRunningLine from "../components/BackupRunningLine";
import RestoreDrillCard from "../components/RestoreDrillCard";
import FolderCopies from "../components/FolderCopies";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, Clock, Database, FlaskConical, Play, ShieldCheck, XCircle } from "lucide-react";
import {
  api,
  BackupSchedule,
  errorMessage,
  formatBytes,
  RestoreTestReport,
} from "../api/client";
import FolderPathInput from "../components/FolderPathInput";
import SwitchedOffNotice from "../components/SwitchedOffNotice";
import SettingsFile from "../components/SettingsFile";
import { useModules } from "../components/useModules";

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const KIND_LABEL: Record<string, string> = {
  BACKUP_SNAPSHOT: "Database + project mirror",
  RESTIC_SNAPSHOT: "Restic encrypted snapshot",
  RESTIC_CHECK: "Restic integrity check",
  RESTORE_TEST: "Restore drill",
};

/** What a restore test looked at. It never tries the copied files themselves. */
function testResult(r: RestoreTestReport): string {
  if (!r.passed) return "Restore test found problems (see the snapshot).";
  const names = r.checks.map((c) => c.check);
  const done = [
    ...(names.includes("restore_into_check_database") ? ["the database copy was restored into a check database"] : []),
    ...(names.includes("restic_dry_run")
      ? ["restic listed what it would restore (no file contents were read; the weekly restore drill reads them)"]
      : []),
  ];
  const untested = names.includes("restic_dry_run") ? "" : " The copied files were not tested.";
  return `Restore test passed: ${done.join("; ")}.${untested}`;
}

const RESULT: Record<string, string> = {
  ok: "OK",
  partial: "Partial: something was left out",
  incomplete: "Incomplete: some files could not be read",
  failed: "Failed",
};

/** A failed run says why in `error`, a run that left something out in `reason`. */
function runResult(name: string, r: { status?: unknown; reason?: unknown; error?: unknown }): string {
  const why = [r.reason, r.error].filter(Boolean).join(" ");
  return `${name}: ${String(r.status ?? "ok")}${why ? ` (${why})` : ""}.`;
}

/** Schedules are kept in UTC; they are shown in this computer's own time. */
export function describeSchedule(s: BackupSchedule): string {
  const when = new Date();
  when.setUTCHours(s.hour, s.minute, 0, 0);
  if (s.cadence === "WEEKLY") {
    const day = (s.weekday + 1) % 7; // theirs starts on Monday, the browser's on Sunday
    when.setUTCDate(when.getUTCDate() + ((day - when.getUTCDay() + 7) % 7));
  }
  const two = (n: number) => String(n).padStart(2, "0");
  if (s.cadence === "HOURLY") return `Every hour at :${two(when.getMinutes())}`;
  const hhmm = `${two(when.getHours())}:${two(when.getMinutes())}`;
  if (s.cadence === "DAILY") return `Daily at ${hhmm}`;
  return `${WEEKDAYS[(when.getDay() + 6) % 7]} at ${hhmm}`;
}

/** Whether a typed path is a cloud folder or inside one. Only for the note before saving. */
function inCloudFolder(path: string, folders: { path: string }[]): boolean {
  const norm = (p: string) => `${p.replace(/[\\/]+$/, "").toLowerCase()}/`.replace(/\\/g, "/");
  return path.trim() !== "" && folders.some((f) => norm(path).startsWith(norm(f.path)));
}

/** Every query for this screen starts with the "backups" group (api/liveEvents.ts). */
const STATUS = ["backups", "status"] as const;
const SCHEDULES = ["backups", "schedules"] as const;
const SNAPSHOTS = ["backups", "snapshots"] as const;
const PLACES = ["backups", "places"] as const;

export default function BackupsPage() {
  const modules = useModules();
  const on = modules.isOn("backups");
  const suggest = modules.ready && on;
  // gcTime 0: nothing kept from an earlier visit is shown as the current state.
  const statusQuery = useQuery({ queryKey: STATUS, queryFn: () => api.backupStatus(), gcTime: 0 });
  const schedulesQuery = useQuery({ queryKey: SCHEDULES, queryFn: () => api.backupSchedules(), gcTime: 0 });
  const snapshotsQuery = useQuery({ queryKey: SNAPSHOTS, queryFn: () => api.backupSnapshots(), gcTime: 0 });
  const placesQuery = useQuery({ queryKey: PLACES, queryFn: () => api.backupSuggestions(), gcTime: 0, enabled: suggest });
  const status = statusQuery.data;
  const schedules = schedulesQuery.data ?? [];
  const snapshots = snapshotsQuery.data ?? [];
  const suggestions = placesQuery.data;
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // What the owner is typing. Until then the field shows what is saved, so a refresh cannot
  // overwrite a half-typed value.
  const [pathDraft, setPathDraft] = useState<string | null>(null);
  const [placeError, setPlaceError] = useState<string | null>(null);
  const [keepDraft, setKeepDraft] = useState<string | null>(null);
  const [keepError, setKeepError] = useState<string | null>(null);
  const [recoveryKey, setRecoveryKey] = useState<string | null>(null);
  const [keyWritten, setKeyWritten] = useState(false);
  const pathInput = pathDraft ?? status?.configured_target ?? "";
  const keepInput = keepDraft ?? String(status?.keep_db_copies ?? 14);

  const reload = () =>
    Promise.allSettled([statusQuery.refetch(), schedulesQuery.refetch(), snapshotsQuery.refetch()]);

  // An action is offered only when the state it acts on is known.
  const statusUnknown = !status || statusQuery.isRefetchError;
  const schedulesStale = schedulesQuery.isRefetchError;
  const failure = [statusQuery, schedulesQuery, snapshotsQuery].find((q) => q.isError);

  /** The buttons stay off until the state shown is the one after the action. */
  const act = async (label: string, fn: () => Promise<string>) => {
    setBusy(label);
    setNotice(null);
    try {
      setNotice(await fn());
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      await reload();
      setBusy(null);
    }
  };

  const savePlace = async () => {
    setBusy("place");
    setPlaceError(null);
    try {
      await api.setBackupTarget(pathInput.trim());
      setNotice(pathInput.trim() ? "Backup folder saved." : "Backups are off.");
      await reload();
      setPathDraft(null);
    } catch (err) {
      setPlaceError(errorMessage(err));
      await reload();
    } finally {
      setBusy(null);
    }
  };

  const saveKeep = async () => {
    setBusy("keep");
    setKeepError(null);
    try {
      const r = await api.setBackupSettings(Number(keepInput));
      setNotice(`Keeping ${r.keep_db_copies} database copies.`);
      await reload();
      setKeepDraft(null);
    } catch (err) {
      setKeepError(errorMessage(err));
      await reload();
    } finally {
      setBusy(null);
    }
  };

  const installRestic = () =>
    act("install-restic", async () => {
      let info = await api.installAddon("restic");
      for (let i = 0; i < 100 && info.state === "installing"; i++) {
        await new Promise((r) => setTimeout(r, 3000));
        info = await api.addon("restic");
      }
      return info.state === "failed" ? `Install failed: ${info.error ?? "unknown error"}` : "restic installed.";
    });

  const setupRestic = async () => {
    setBusy("setup-restic");
    setNotice(null);
    try {
      const r = await api.setupRestic();
      setKeyWritten(false);
      setRecoveryKey(r.recovery_key);
      if (!r.recovery_key) setNotice(r.message);
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      await reload();
      setBusy(null);
    }
  };

  const sizes = status?.sizes;
  const sizeLine = sizes
    ? `Database copies${sizes.database.on_this_computer ? " on this computer" : ""}: ${sizes.database.count ?? "?"}${sizes.database.bytes != null ? `, ${formatBytes(sizes.database.bytes)}` : ""} · Files: ${
        sizes.files.bytes != null ? formatBytes(sizes.files.bytes) : `not measured (${sizes.files.reason ?? "unknown"})`
      }`
    : null;
  const resticInstalled = !!status?.available_tools?.restic;

  const fullBackup = schedules.find((s) => s.kind === "FULL_BACKUP");
  // Each card says where the latest run really put the copy, not where it would go now.
  // A green mark only for a run that left nothing out.
  const when = (iso: string, result: string) =>
    `${new Date(iso).toLocaleDateString()}${result === "ok" ? "" : ` (${result})`}`;
  const local = status?.local_copy;
  const offsite = status?.offsite_copy;
  const copies = [
    { label: "Primary", detail: "Live database & watched folders", ok: true },
    {
      label: "Local copy",
      detail: !status
        ? "Checking…"
        : !local
          ? status.configured_target ? "No backup recorded yet" : "No backup folder chosen yet"
          : local.database_only
            ? `Database copy only, ${local.place ?? "on this computer"} · ${when(local.created_at, local.status)}`
            : `${local.place} · ${when(local.created_at, local.status)}`,
      ok: !!local && !local.database_only && local.status === "ok",
    },
    {
      label: "Off-site (restic)",
      detail: !status
        ? "Checking…"
        : !offsite
          ? status.restic_repository_configured
            ? `Configured, no snapshot yet${status.restic_offsite ? "" : " · not a cloud place, so not counted as off-site"}`
            : "Versioned backups not set up"
          : !offsite.sent
            ? `Nothing was sent by the run of ${new Date(offsite.created_at).toLocaleDateString()}`
            : `Last snapshot ${when(offsite.created_at, offsite.status)}${
                offsite.offsite ? "" : " · not a cloud place, so not counted as off-site"
              }${offsite.with_database ? "" : " · without the database"}`,
      ok: !!offsite && offsite.sent && offsite.offsite && offsite.status === "ok",
    },
  ];

  return (
    <div className="space-y-4">
      <BackupRunningLine onEnd={() => void reload()} />
      <FolderCopies />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-400">3 copies, 2 kinds of storage, 1 off-site. Restore tests never touch your files or the live database.</p>
        <button
          type="button"
          hidden={!on}
          disabled={busy !== null || !fullBackup || schedulesStale || statusQuery.isRefetchError}
          onClick={() =>
            fullBackup &&
            act("full", async () => {
              return runResult("Full snapshot finished", await api.runBackupSchedule(fullBackup.id));
            })
          }
          className="flex items-center gap-2 rounded-xl bg-linear-to-r/srgb from-violet-600 to-indigo-600 px-3.5 py-2 text-xs font-semibold text-white ring-1 ring-white/15 hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50"
        >
          <Database className="h-3.5 w-3.5" /> {busy === "full" ? "Running snapshot…" : "Run Full Snapshot"}
        </button>
      </div>

      {notice && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">{notice}</div>
      )}

      {failure && (
        <div role="alert" className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
          {failure.isRefetchError ? "Could not refresh" : "Could not load everything"} ({errorMessage(failure.error)}).
          {failure.isRefetchError && " What you see may be old."}{" "}
          <button type="button" onClick={() => void reload()} className="underline">
            Try again
          </button>
        </div>
      )}

      {/* Two separate facts: a backup is not a tested backup. */}
      <div className="surface-card grid grid-cols-1 gap-3 rounded-2xl p-4 text-xs sm:grid-cols-2">
        <div>
          <h3 className="font-display text-sm font-bold text-white">Last backup</h3>
          {!status ? (
            <div className="mt-1 text-slate-400">Checking…</div>
          ) : status.last_backup ? (
            <div className={`mt-1 ${status.last_backup.status === "ok" ? "text-emerald-300" : "text-rose-300"}`}>
              {new Date(status.last_backup.created_at).toLocaleString()} · {RESULT[status.last_backup.status] ?? status.last_backup.status}
            </div>
          ) : (
            <div className="mt-1 text-amber-300">None recorded</div>
          )}
          {status?.last_backup?.status === "incomplete" && (
            <div className="mt-1 text-amber-300">
              {status.last_backup.unread_paths?.length ? (
                <>
                  Not in this backup:
                  <ul className="mt-0.5 break-all font-mono text-[11px]">
                    {status.last_backup.unread_paths.map((p) => (
                      <li key={p}>{p}</li>
                    ))}
                  </ul>
                  {(status.last_backup.unread_files ?? 0) > status.last_backup.unread_paths.length &&
                    `and ${(status.last_backup.unread_files ?? 0) - status.last_backup.unread_paths.length} more.`}
                </>
              ) : (
                "restic did not say which files it could not read."
              )}
            </div>
          )}
        </div>
        <div>
          <h3 className="font-display text-sm font-bold text-white">Last restore test</h3>
          {!status ? (
            <div className="mt-1 text-slate-400">Checking…</div>
          ) : status.last_restore_test ? (
            <>
              <div className={`mt-1 ${status.last_restore_test.passed ? "text-emerald-300" : "text-rose-300"}`}>
                {new Date(status.last_restore_test.tested_at).toLocaleString()} · {status.last_restore_test.passed ? "Passed" : "Failed"}
              </div>
              {status.last_backup && status.last_restore_test.backup_created_at !== status.last_backup.created_at && (
                <div className="mt-0.5 text-amber-300">The latest backup has not been tested.</div>
              )}
            </>
          ) : (
            <div className="mt-1 text-amber-300">Never run</div>
          )}
        </div>
      </div>

      <RestoreDrillCard scheduled={on} onRan={() => void reload()} />

      {!on && <SwitchedOffNotice detail="No new backups are made. What you already have is kept, listed here and can still be tested." />}

      {on && (
      <div className="surface-card space-y-3 rounded-2xl p-4">
        <h3 className="font-display text-sm font-bold text-white">Backup place</h3>
        <p className="text-xs text-slate-400">
          Anyone who can open the backup place can read the plain copy of the database in it.
        </p>
        <div className="text-xs text-slate-300">
          Current folder: <span className="font-mono">{status ? (status.configured_target ?? "none chosen (backups are off)") : "checking…"}</span>
        </div>
        <div className="flex flex-wrap items-start gap-2">
          <div className="min-w-[16rem] flex-1">
            <FolderPathInput
              id="backup-folder"
              label="Backup folder"
              value={pathInput}
              onChange={setPathDraft}
              placeholder="D:\Backups"
            />
          </div>
          <button
            type="button"
            disabled={busy !== null || statusUnknown}
            onClick={savePlace}
            className="rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {busy === "place" ? "Saving…" : "Save"}
          </button>
        </div>
        {placeError && <div className="text-xs text-rose-300">{placeError}</div>}
        {pathDraft !== null && suggestions && inCloudFolder(pathInput, suggestions.cloud_folders) && (
          <div className="text-xs text-amber-300">
            This is a cloud folder. Nothing is sent to it until versioned backups are set up.
          </div>
        )}
        {suggestions && (suggestions.drives.length > 0 || suggestions.cloud_folders.length > 0) && (
          <div className="flex flex-wrap gap-1.5 text-[11px]">
            {suggestions.drives.map((d) => (
              <button
                key={d.path}
                type="button"
                onClick={() => setPathDraft(d.path)}
                className="rounded-md border border-white/10 bg-white/4 px-2 py-1 text-slate-300 hover:bg-white/8"
              >
                {d.label} (<PathText value={d.path} />) · Drive, {formatBytes(d.free_bytes)} free
              </button>
            ))}
            {suggestions.cloud_folders.map((c) => (
              <button
                key={c.path}
                type="button"
                onClick={() => setPathDraft(c.path)}
                className="rounded-md border border-sky-400/20 bg-sky-500/10 px-2 py-1 text-sky-200 hover:bg-sky-500/20"
              >
                {c.name} (<PathText value={c.path} />) · Cloud folder, encrypted only
              </button>
            ))}
          </div>
        )}
        <div className="text-[11px] text-slate-400">You can also type or browse to any other folder.</div>
        {status?.method && <div className="text-xs text-slate-200">How backups run: {status.method.label}</div>}
        {status?.restic_repository && (
          <div className="text-xs text-slate-300">
            Versioned backups are in: <span className="select-all break-all font-mono">{status.restic_repository}</span>
          </div>
        )}
        {status?.cloud_warning && <div className="text-xs text-amber-300">{status.cloud_warning}</div>}
        {(status?.plain_copies_in_cloud?.length ?? 0) > 0 ? (
          <div className="text-xs text-rose-300">
            Earlier backups left unencrypted copies in this cloud place: {status?.plain_copies_in_cloud?.join("; ")}.
            Solid Engine does not delete them. Look inside each folder before you remove anything.
          </div>
        ) : (
          (sizes?.plain_dumps_in_cloud ?? 0) > 0 && (
            <div className="text-xs text-rose-300">
              {sizes?.plain_dumps_in_cloud} unencrypted database copies from earlier backups are in this cloud
              place, in {sizes?.plain_dump_folders?.join("; ") || "a db_snapshots folder"}. Solid Engine does
              not delete them.
            </div>
          )
        )}
        {status?.configured_target && !status.restic_set_up && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            {!resticInstalled ? (
              <button
                type="button"
                disabled={busy !== null || statusUnknown}
                onClick={installRestic}
                className="rounded-lg border border-emerald-400/30 bg-emerald-500/10 px-3 py-1.5 font-medium text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-50"
              >
                {busy === "install-restic" ? "Installing restic…" : "Install restic (about 30 MB)"}
              </button>
            ) : (
              <button
                type="button"
                disabled={busy !== null || statusUnknown}
                onClick={setupRestic}
                className="rounded-lg border border-emerald-400/30 bg-emerald-500/10 px-3 py-1.5 font-medium text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-50"
              >
                {busy === "setup-restic"
                  ? "Setting up…"
                  : status.restic_repository_configured
                    ? "Set up versioned backups here"
                    : "Set up versioned backups"}
              </button>
            )}
            {status.restic_repository_configured ? (
              <span className="text-amber-300">
                Versioned backups are not set up in this folder yet. Your files are not backed up until you do.
              </span>
            ) : (
              <span className="text-slate-400">Keeps older versions and encrypts the backup.</span>
            )}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2 border-t border-white/5 pt-3 text-xs text-slate-300">
          <label htmlFor="keep-copies">Database copies to keep</label>
          <input
            id="keep-copies"
            type="number"
            min={1}
            max={365}
            value={keepInput}
            onChange={(e) => setKeepDraft(e.target.value)}
            className="w-20 rounded-lg border border-white/10 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
          />
          <button
            type="button"
            disabled={busy !== null || statusUnknown}
            onClick={saveKeep}
            aria-label="Save copies to keep"
            className="rounded-lg bg-indigo-600 px-3 py-1 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            Save
          </button>
          {keepError && <span className="text-rose-300">{keepError}</span>}
        </div>
        {sizeLine && <div className="font-mono text-[11px] text-slate-400">Backup size: {sizeLine}</div>}
        {sizes?.files.earlier_folder && (
          <div className="text-[11px] text-slate-400">
            Earlier versions: {formatBytes(sizes.files.earlier_bytes ?? 0)} in <PathText value={sizes.files.earlier_folder} />. The app
            never deletes them. A file you seal in the vault or purge later stays readable there.
          </div>
        )}
      </div>
      )}

      {recoveryKey && (
        <div role="dialog" aria-label="Recovery key" className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="surface-card w-full max-w-md space-y-3 rounded-2xl p-5">
            <h3 className="font-display text-sm font-bold text-white">Write down your recovery key</h3>
            <p className="text-xs text-slate-300">
              This key opens your backups if this PC is lost. It is shown only once and cannot be shown again.
            </p>
            <div className="select-all rounded-lg bg-slate-950 p-3 text-center font-mono text-sm tracking-wider text-emerald-300">
              {recoveryKey}
            </div>
            <button
              type="button"
              onClick={() => void navigator.clipboard?.writeText(recoveryKey)}
              className="rounded-lg border border-white/10 px-3 py-1.5 text-xs text-slate-200 hover:bg-white/6"
            >
              Copy
            </button>
            <label className="flex items-center gap-2 text-xs text-slate-200">
              <input type="checkbox" checked={keyWritten} onChange={(e) => setKeyWritten(e.target.checked)} />I have written it down
            </label>
            <button
              type="button"
              disabled={!keyWritten}
              onClick={() => setRecoveryKey(null)}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              Close
            </button>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {copies.map((c, i) => (
          <div key={c.label} className="surface-card rounded-2xl p-4">
            <div className="flex items-center justify-between">
              <span className="font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-500">Copy {i + 1}</span>
              {c.ok ? <CheckCircle2 className="h-4 w-4 text-emerald-400" /> : <XCircle className="h-4 w-4 text-amber-400" />}
            </div>
            <div className="mt-1 font-display text-sm font-bold text-white">{c.label}</div>
            <div className="break-words font-mono text-[10px] text-slate-400">{c.detail}</div>
          </div>
        ))}
      </div>

      <div className={`grid grid-cols-1 gap-4 ${on ? "xl:grid-cols-[1.4fr_1fr]" : ""}`}>
        <div className="surface-card rounded-2xl p-4">
          <h3 className="font-display text-sm font-bold text-white">Backup history</h3>
          {!snapshotsQuery.data ? (
            <div className="mt-3 text-xs text-slate-400">{snapshotsQuery.isError ? "Not loaded." : "Checking…"}</div>
          ) : snapshots.length === 0 ? (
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
                        disabled={busy !== null || snapshotsQuery.isRefetchError}
                        onClick={() =>
                          act(`rt-${s.id}`, async () => testResult(await api.restoreTest(s.id)))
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

        {on && (
        <div className="surface-card rounded-2xl p-4">
          <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <Clock className="h-4 w-4 text-indigo-400" /> Automated Schedules
          </h3>
          <div className="mt-3 space-y-2">
            {schedules.map((s) => {
              // A restic job does nothing until versioned backups are set up, so it is not "active".
              const notSetUp = s.kind.startsWith("RESTIC") && !!status && !status.restic_set_up;
              return (
              <div key={s.id} className="surface-inset rounded-xl p-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-white">{s.name}</span>
                  <button
                    type="button"
                    disabled={busy !== null || schedulesStale || notSetUp}
                    onClick={() =>
                      act(`toggle-${s.id}`, async () => {
                        const r = await api.updateBackupSchedule(s.id, { enabled: !s.enabled });
                        return `${r.name} ${r.enabled ? "activated" : "paused"}.`;
                      })
                    }
                    className={`rounded-md px-2 py-0.5 font-mono text-[10px] font-bold disabled:opacity-50 ${
                      s.enabled && !notSetUp ? "bg-emerald-500/15 text-emerald-300" : "bg-white/6 text-slate-400"
                    }`}
                  >
                    {notSetUp ? "NOT SET UP" : s.enabled ? "ACTIVE" : "PAUSED"}
                  </button>
                </div>
                <div className="mt-1 flex items-center justify-between font-mono text-[10px] text-slate-400">
                  <span>{describeSchedule(s)}</span>
                  <button
                    type="button"
                    disabled={busy !== null || schedulesStale}
                    onClick={() =>
                      act(`run-${s.id}`, async () => {
                        return runResult(s.name, await api.runBackupSchedule(s.id));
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
              );
            })}
          </div>
          <div className="mt-3 flex items-center gap-1.5 font-mono text-[10px] text-slate-500">
            <ShieldCheck className="h-3 w-3" />
            Tools: {Object.entries(status?.available_tools ?? {}).filter(([, ok]) => ok).map(([k]) => k).join(", ") || (status ? "none detected" : "checking…")}
          </div>
        </div>
        )}
      </div>

      <SettingsFile />
    </div>
  );
}
