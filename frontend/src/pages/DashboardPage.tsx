import React, { useRef, useState } from "react";
import PathText from "../components/PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  Cpu,
  DollarSign,
  FolderOpen,
  FolderPlus,
  HardDrive,
  RefreshCw,
  Shield,
  Zap,
} from "lucide-react";
import {
  api,
  AppTab,
  formatBytes,
  ApiError,
  errorMessage,
  ProcessingLevel,
  SubfolderLevel,
  WatchedRoot,
} from "../api/client";
import { askAgain, gpuStatusQuery, rootsQuery, summaryQuery, usageTodayQuery } from "../api/queries";
import AccuracyPanel from "../components/AccuracyPanel";
import WorkloadPanel from "../components/WorkloadPanel";
import ProjectHealthPanel from "../components/ProjectHealthPanel";
import RenewalAlertsPanel from "../components/RenewalAlertsPanel";
import NewComputerCard from "../components/NewComputerCard";
import DatabasePlaceCard from "../components/DatabasePlaceCard";
import { folderName, PICKER_HINT, unquoted, useFolderPicker } from "../components/useFolderPicker";
import RelocationCard from "../components/RelocationCard";
import FindFolderCard from "../components/FindFolderCard";
import SetupGuideCard from "../components/SetupGuideCard";
import { stateLine } from "../lib/workloadLine";
import StopAppButton from "../components/StopAppButton";
import SystemAlertsPanel from "../components/SystemAlertsPanel";
import SystemOverviewCards from "../components/SystemOverviewCards";
import type { LiveEvent } from "../components/LiveToastFeed";
import { useModules } from "../components/useModules";

const LEVEL_OPTIONS: { value: ProcessingLevel; label: string; badge: string }[] = [
  { value: "full", label: "Full — read, search, sort", badge: "Full" },
  { value: "read", label: "Read — searchable, no AI sorting", badge: "Read" },
  { value: "list", label: "List only — names and sizes", badge: "List only" },
];

function levelBadge(level: ProcessingLevel): string {
  return LEVEL_OPTIONS.find((o) => o.value === level)?.badge ?? level;
}

/** What has happened to a folder's files so far. A list-only folder is never read. */
function folderProgress(
  counts: { found: number; read: number; waiting: number } | undefined,
  level: ProcessingLevel
): string {
  if (!counts) return "No files found yet";
  const found = `${counts.found.toLocaleString()} files found`;
  if (level === "list") return found;
  return `${found} · ${counts.read.toLocaleString()} read · ${counts.waiting.toLocaleString()} waiting`;
}

function RootSettings({
  root,
  onSaved,
  onMessage,
}: {
  root: WatchedRoot;
  onSaved: () => Promise<void>;
  onMessage: (m: string) => void;
}) {
  const prefix = root.root_path.replace(/[\\/]+$/, "");
  const toRelative = (key: string) => {
    const norm = key.replace(/\\/g, "/");
    const base = prefix.replace(/\\/g, "/");
    if (norm.toLowerCase().startsWith(`${base.toLowerCase()}/`)) return norm.slice(base.length + 1);
    return key;
  };
  const [level, setLevel] = useState<ProcessingLevel>(root.processing_level ?? "full");
  const [overrides, setOverrides] = useState<{ path: string; level: SubfolderLevel }[]>(
    Object.entries(root.folder_levels ?? {}).map(([path, lvl]) => ({ path: toRelative(path), level: lvl }))
  );
  const [globs, setGlobs] = useState((root.ignore_globs ?? []).join("\n"));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const folder_levels: Record<string, SubfolderLevel> = {};
      for (const o of overrides) {
        if (o.path.trim()) folder_levels[o.path.trim()] = o.level;
      }
      await api.updateRoot(root.id, {
        processing_level: level,
        folder_levels,
        ignore_globs: globs.split("\n").map((g) => g.trim()).filter(Boolean),
      });
      await api.reconcileRoot(root.id, true);
      onMessage(`Saved settings for '${root.name}'. Re-scanning in the background.`);
      await onSaved();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  /** Making a folder private needs no question; allowing cloud AI does. */
  const setPrivate = async (local_only: boolean) => {
    if (
      !local_only &&
      !window.confirm(
        `Allow cloud AI for '${root.name}'? The names and text of its files may then be sent to Claude or DeepSeek, to sort them, compare them or answer your questions. Folder paths are not sent. Files that look private still stay on this computer, and a picture with no readable text still asks first. Cloud Offload can then upload its files when you ask it to.`
      )
    ) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await api.updateRoot(root.id, { local_only });
      onMessage(
        local_only
          ? `'${root.name}' is now private: nothing more from it goes to cloud AI, and sends waiting for your OK are withdrawn. What was sent before cannot be taken back.`
          : `Cloud AI is now allowed for '${root.name}'.`
      );
      await onSaved();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const selectCls =
    "rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-xs text-slate-200 disabled:opacity-50";

  return (
    <div className="mt-3 w-full space-y-3 border-t border-white/6 pt-3 text-xs text-slate-300">
      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-rose-200">{error}</div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <span>
          {root.local_only
            ? "Private: nothing from this folder is sent to cloud AI."
            : "Cloud AI allowed: names and text of its files may be sent to cloud AI."}
        </span>
        {root.is_intake ? (
          <span className="text-slate-400">An intake folder is always private.</span>
        ) : (
          <button
            type="button"
            disabled={saving}
            onClick={() => setPrivate(!root.local_only)}
            className="rounded-lg border border-white/10 bg-white/4 px-2.5 py-1 text-slate-300 hover:bg-white/8 disabled:opacity-50"
          >
            {root.local_only ? "Allow cloud AI" : "Make private"}
          </button>
        )}
      </div>
      <label className="block">
        Folder level
        <select
          aria-label="Folder level"
          value={level}
          disabled={saving}
          onChange={(e) => setLevel(e.target.value as ProcessingLevel)}
          className={`mt-1 block ${selectCls}`}
        >
          {LEVEL_OPTIONS.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      </label>

      <div>
        <div className="mb-1">Subfolder overrides</div>
        <div className="space-y-1.5">
          {overrides.map((o, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <input
                aria-label="Subfolder path"
                value={o.path}
                disabled={saving}
                onChange={(e) =>
                  setOverrides((prev) => prev.map((x, j) => (j === i ? { ...x, path: e.target.value } : x)))
                }
                placeholder="relative/subfolder"
                className="min-w-48 flex-1 rounded-lg border border-white/10 bg-black/40 px-2 py-1 font-mono text-xs text-white placeholder-slate-500"
              />
              <select
                aria-label="Subfolder level"
                value={o.level}
                disabled={saving}
                onChange={(e) =>
                  setOverrides((prev) =>
                    prev.map((x, j) => (j === i ? { ...x, level: e.target.value as SubfolderLevel } : x))
                  )
                }
                className={selectCls}
              >
                <option value="skip">Skip</option>
                {LEVEL_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={saving}
                onClick={() => setOverrides((prev) => prev.filter((_, j) => j !== i))}
                className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-2 py-1 text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
              >
                Remove
              </button>
            </div>
          ))}
        </div>
        <button
          type="button"
          disabled={saving}
          onClick={() => setOverrides((prev) => [...prev, { path: "", level: "skip" }])}
          className="mt-1.5 rounded-lg border border-white/10 bg-white/4 px-2.5 py-1 text-slate-300 hover:bg-white/8 disabled:opacity-50"
        >
          Add override
        </button>
      </div>

      <label className="block">
        Skip list (one pattern per line, e.g. node_modules or *.tmp)
        <textarea
          aria-label="Skip list"
          value={globs}
          disabled={saving}
          onChange={(e) => setGlobs(e.target.value)}
          rows={3}
          className="mt-1 w-full rounded-lg border border-white/10 bg-black/40 px-2 py-1 font-mono text-xs text-white"
        />
      </label>

      <button
        type="button"
        disabled={saving}
        onClick={save}
        className="rounded-xl bg-linear-to-r/srgb from-violet-600 to-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50"
      >
        {saving ? "Saving..." : "Save"}
      </button>
    </div>
  );
}

export default function DashboardPage({
  onNavigate,
  liveEvents = [],
}: {
  onNavigate?: (tab: AppTab) => void;
  liveEvents?: LiveEvent[];
}) {
  const modules = useModules();
  const client = useQueryClient();
  const summaryResult = useQuery(summaryQuery);
  const gpuResult = useQuery(gpuStatusQuery);
  const usageResult = useQuery(usageTodayQuery);
  const rootsResult = useQuery(rootsQuery);
  // A warning beside a folder: its absence claims nothing, so a failed question shows nothing.
  const syncWarnings =
    useQuery({ queryKey: ["system", "sync-warnings"], queryFn: () => api.rootSyncWarnings(), gcTime: 0 }).data ?? {};
  // Files per folder. Asked again while some are still waiting; a failed question shows nothing.
  const fileCounts = useQuery({
    queryKey: ["system", "file-counts"],
    queryFn: () => api.rootFileCounts(),
    gcTime: 0,
    refetchInterval: (q) => (Object.values(q.state.data ?? {}).some((c) => c.waiting > 0) ? 5000 : false),
  }).data;
  // Why files wait, shown on the folder's own row; the same question as the panel above.
  const workload = useQuery({ queryKey: ["workload", "status"], queryFn: () => api.workload(), gcTime: 0 }).data;
  const summary = summaryResult.data;
  const gpu = gpuResult.data;
  const usage = usageResult.data;
  const roots = rootsResult.data ?? [];
  const failed = [summaryResult, gpuResult, usageResult, rootsResult].find((q) => q.isError);
  // Until a name is typed, the folder's own name is offered.
  const [nameDraft, setName] = useState<string | null>(null);
  const [rootPath, setRootPath] = useState("");
  const name = nameDraft ?? folderName(rootPath);
  const [adding, setAdding] = useState(false);
  // What happened to the last press of the Add button, said beside it.
  const [addResult, setAddResult] = useState<{ ok: boolean; text: string } | null>(null);
  const picker = useFolderPicker();
  const addForm = useRef<HTMLFormElement>(null);
  const [localOnly, setLocalOnly] = useState(true);
  const [isIntake, setIsIntake] = useState(false);
  const [isProjectContainer, setIsProjectContainer] = useState(false);
  const [usePolling, setUsePolling] = useState(false);
  const [newLevel, setNewLevel] = useState<ProcessingLevel>("full");
  const [settingsOpenId, setSettingsOpenId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  /** A folder's buttons stay off while an action runs and while the list may be old. */
  const locked = busyId !== null || rootsResult.isRefetchError;

  const reload = async () => {
    await askAgain(client);
  };

  const chooseFolder = async () => {
    setAddResult(null);
    const path = await picker.pick();
    if (!path) return;
    setRootPath(path);
    addForm.current?.scrollIntoView?.({ behavior: "smooth", block: "center" });
  };

  const handleAddRoot = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!rootPath.trim()) return void chooseFolder(); // never a press that does nothing
    if (!name.trim()) return setAddResult({ ok: false, text: "Give the folder a name." });
    setAdding(true);
    setAddResult(null);
    try {
      const folder = {
        name: name.trim(),
        root_path: rootPath,
        local_only: isIntake || localOnly,
        is_intake: isIntake,
        is_project_container: isProjectContainer,
        use_polling: usePolling,
        processing_level: newLevel,
      };
      const created = await api.createRoot(folder).catch((err) => {
        // An intake folder that a cloud drive uploads is added only after a second yes.
        const synced = isIntake && err instanceof ApiError && err.status === 409 && /uploaded by/.test(err.message);
        if (!synced || !window.confirm(`${err.message}\n\nUse it anyway?`)) throw err;
        return api.createRoot({ ...folder, confirm_synced: true });
      });
      setName(null);
      setRootPath("");
      setLocalOnly(true); // every new folder starts private, also the second one
      setIsIntake(false);
      setIsProjectContainer(false);
      setUsePolling(false);
      setNewLevel("full");
      await api.reconcileRoot(created.id, true);
      setAddResult({ ok: true, text: "Folder added. Listing its files in the background; reading follows in small batches." });
    } catch (err) {
      setAddResult({ ok: false, text: errorMessage(err) });
    }
    await reload(); // also after a failure: the folder may have been added
    setAdding(false);
  };

  const handleReconcile = async (id: string) => {
    setBusyId(id);
    try {
      await api.reconcileRoot(id, true);
      setMessage("Scan started in the background.");
    } catch (err) {
      setMessage(errorMessage(err));
    }
    await reload();
    setBusyId(null);
  };

  const handleToggleRoot = async (
    r: WatchedRoot,
    patch: { enabled?: boolean; use_polling?: boolean }
  ) => {
    setBusyId(r.id);
    try {
      await api.updateRoot(r.id, patch);
      setMessage(`Updated settings for '${r.name}'.`);
    } catch (err) {
      setMessage(errorMessage(err));
    }
    await reload();
    setBusyId(null);
  };

  const handleDeleteRoot = async (r: WatchedRoot) => {
    if (
      !window.confirm(
        `Remove watched root '${r.name}' from Solid Engine? Files on disk will NOT be deleted and the activity history is kept. Tags, links and pending approvals for its files are forgotten.`
      )
    ) {
      return;
    }
    setBusyId(r.id);
    try {
      await api.deleteRoot(r.id);
      setMessage(`Removed watched folder '${r.name}' (disk files preserved).`);
    } catch (err) {
      setMessage(errorMessage(err));
    }
    await reload();
    setBusyId(null);
  };

  /** A figure that has not been answered is a dash, never a zero. */
  const figure = (value: number | undefined) => (value === undefined ? "–" : value.toLocaleString());
  const totalAssets = summary?.total_assets ?? 0;
  const healthPct =
    totalAssets > 0
      ? Math.max(0, Math.min(100, Math.round(((totalAssets - (summary?.missing_count ?? 0)) / totalAssets) * 100)))
      : 100;
  const ringDash = 226.2;
  const ringOffset = summary ? ringDash * (1 - healthPct / 100) : ringDash;

  const vramPct =
    gpu && gpu.vram_total_mb > 0 ? Math.round((gpu.vram_used_mb / gpu.vram_total_mb) * 100) : 0;
  const spendPct =
    usage && usage.daily_cap_usd > 0
      ? Math.min(100, Math.round((usage.today_spend_usd / usage.daily_cap_usd) * 100))
      : 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs text-slate-400">
          <span>{figure(summary?.total_roots)} watched folders</span>
          <span>·</span>
          <span>{figure(summary?.total_projects)} active projects</span>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void reload()}
            className="flex items-center gap-2 rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/8"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Refresh page
          </button>
          <StopAppButton />
        </div>
      </div>

      {message && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-sm text-indigo-200">
          {message}
        </div>
      )}

      {failed && (
        <div role="alert" className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-4 py-2 text-sm text-amber-200">
          Could not load part of this page ({errorMessage(failed.error)}).
          {failed.data ? " What you see may be old." : ""}{" "}
          <button type="button" onClick={() => void reload()} className="underline">
            Try again
          </button>
        </div>
      )}

      <DatabasePlaceCard />
      <RelocationCard />
      <FindFolderCard />
      <SetupGuideCard onNavigate={onNavigate} />

      {rootsResult.data?.length === 0 && (
        <div className="surface-card flex flex-wrap items-center justify-between gap-3 rounded-2xl p-5">
          <div>
            <h2 className="font-display text-base font-bold text-white">Add your first folder</h2>
            <p className="mt-1 text-xs text-slate-400">
              Solid Engine only looks at folders you add. Files are never deleted by it.
            </p>
          </div>
          <button
            type="button"
            disabled={picker.open}
            onClick={() => void chooseFolder()}
            className="flex items-center gap-2 rounded-xl bg-linear-to-r/srgb from-violet-600 to-indigo-600 px-4 py-2 text-sm font-medium text-white hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50"
          >
            <FolderPlus className="h-4 w-4" /> Choose a folder…
          </button>
        </div>
      )}

      <NewComputerCard />

      {/* Watched Roots */}
      <div className="surface-card rounded-2xl p-5">
        <h2 className="mb-4 flex items-center gap-2 font-display text-base font-bold text-white">
          <HardDrive className="h-5 w-5 text-sky-400" /> Watched Folders
        </h2>

        <form ref={addForm} onSubmit={handleAddRoot} className="mb-5 grid grid-cols-1 gap-3 md:grid-cols-12">
          <div className="text-xs text-slate-300 md:col-span-12">
            <label htmlFor="new-folder-path">Folder</label>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={picker.open}
                onClick={() => void chooseFolder()}
                className="flex items-center gap-2 rounded-xl border border-indigo-400/40 bg-indigo-500/15 px-4 py-2 text-sm font-medium text-indigo-100 hover:bg-indigo-500/25 disabled:opacity-50"
              >
                <FolderOpen className="h-4 w-4" /> {rootPath ? "Choose another…" : "Choose folder…"}
              </button>
              <input
                id="new-folder-path"
                value={rootPath}
                onChange={(e) => setRootPath(unquoted(e.target.value))}
                placeholder="or paste a path, e.g. D:\Projects"
                className="min-w-[12rem] flex-1 rounded-xl border border-white/10 bg-black/40 px-3 py-2 font-mono text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-hidden"
              />
            </div>
            {picker.open && <p className="mt-1 text-slate-400">{PICKER_HINT}</p>}
            {picker.error && <p className="mt-1 text-rose-300">{picker.error}</p>}
          </div>
          <label className="text-xs text-slate-300 md:col-span-6">
            Name
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Photos"
              className="mt-1 block w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-hidden"
            />
          </label>
          <label className="flex items-center gap-2 self-end py-2 text-xs text-slate-300 md:col-span-6">
            <input
              type="checkbox"
              checked={isIntake || localOnly}
              disabled={isIntake}
              onChange={(e) => setLocalOnly(e.target.checked)}
            />
            Private: never sent to cloud AI
          </label>
          <label className="flex items-center gap-2 text-xs text-slate-300 md:col-span-12">
            <input type="checkbox" checked={isIntake} onChange={(e) => setIsIntake(e.target.checked)} />
            This is an intake folder: new files and scans are dropped here and only suggested for filing
          </label>
          <fieldset className="text-xs text-slate-300 md:col-span-12">
            <legend>What should happen with its files?</legend>
            <div className="mt-1 flex flex-wrap gap-2">
              {LEVEL_OPTIONS.map((o) => (
                <label
                  key={o.value}
                  className={`flex cursor-pointer items-center gap-2 rounded-xl border px-3 py-2 ${
                    newLevel === o.value ? "border-indigo-400/60 bg-indigo-500/15 text-white" : "border-white/10 bg-black/30"
                  }`}
                >
                  <input
                    type="radio"
                    name="new-folder-level"
                    checked={newLevel === o.value}
                    onChange={() => setNewLevel(o.value)}
                  />
                  {o.label}
                </label>
              ))}
            </div>
            {newLevel === "list" && (
              <p className="mt-1 text-amber-300">
                The files will not be read, so search finds them by name only, not by what is in them.
              </p>
            )}
          </fieldset>
          <button
            type="submit"
            disabled={adding}
            className="flex items-center justify-center gap-2 rounded-xl bg-linear-to-r/srgb from-violet-600 to-indigo-600 px-4 py-2 text-sm font-medium text-white hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50 md:col-span-3"
          >
            <FolderPlus className="h-4 w-4" /> Add Watched Folder
          </button>
          {addResult && (
            <p
              role="status"
              className={`self-center text-sm md:col-span-9 ${addResult.ok ? "text-emerald-300" : "text-rose-300"}`}
            >
              {addResult.text}
            </p>
          )}
          <details className="text-xs text-slate-300 md:col-span-12">
            <summary className="cursor-pointer text-slate-400">More options</summary>
            <div className="mt-2 flex flex-wrap gap-4">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={isProjectContainer}
                  onChange={(e) => setIsProjectContainer(e.target.checked)}
                />
                Code Projects Dir
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={usePolling} onChange={(e) => setUsePolling(e.target.checked)} />
                USB / NAS Polling Mode
              </label>
            </div>
          </details>
        </form>

        <div className="space-y-2.5">
          {roots.map((r) => (
            <div
              key={r.id}
              className="surface-inset flex flex-wrap items-center justify-between gap-3 rounded-xl p-3.5"
            >
              <div>
                <div className="flex flex-wrap items-center gap-2 font-medium text-white">
                  <span>{r.name}</span>
                  <span className="rounded-sm bg-white/8 px-2 py-0.5 text-xs text-slate-300">
                    {levelBadge(r.processing_level)}
                  </span>
                  {r.system_folder && (
                    <span className="rounded-sm bg-amber-500/15 px-2 py-0.5 text-xs text-amber-300">
                      System folder: list only
                    </span>
                  )}
                  {r.local_only && (
                    <span className="inline-flex items-center gap-1 rounded-sm bg-emerald-500/15 px-2 py-0.5 text-xs text-emerald-300">
                      <Shield className="h-3 w-3" /> Local-Only
                    </span>
                  )}
                  {!r.local_only && (
                    <span className="rounded-sm bg-sky-500/15 px-2 py-0.5 text-xs text-sky-300">
                      Cloud AI allowed
                    </span>
                  )}
                  {syncWarnings[r.id] && (
                    <span className="rounded-sm bg-amber-500/15 px-2 py-0.5 text-xs text-amber-300">
                      Syncs to {syncWarnings[r.id].join(", ")}: its quarantine and vault sync too
                    </span>
                  )}
                  {r.is_intake && (
                    <span className="rounded-sm bg-indigo-500/15 px-2 py-0.5 text-xs text-indigo-300">
                      Intake: only suggests
                    </span>
                  )}
                  {r.is_project_container && (
                    <span className="rounded-sm bg-violet-500/15 px-2 py-0.5 text-xs text-violet-300">
                      Repo Container
                    </span>
                  )}
                  {r.use_polling && (
                    <span className="rounded-sm bg-sky-500/15 px-2 py-0.5 text-xs text-sky-300">
                      Polling ({r.poll_interval_seconds ?? 10}s)
                    </span>
                  )}
                  {!r.enabled && (
                    <span className="rounded-sm bg-amber-500/15 px-2 py-0.5 text-xs text-amber-300">
                      Paused
                    </span>
                  )}
                </div>
                <p className="font-mono text-xs text-slate-400"><PathText value={r.root_path} /></p>
                {r.paused_as_away && (
                  <p className="text-xs text-amber-200">
                    An earlier start paused this folder because it was not there. If its drive was only
                    unplugged, plug it in and press Resume.
                  </p>
                )}
                {fileCounts && (
                  <p className="text-xs text-slate-300 tabular-nums">
                    {folderProgress(fileCounts[r.id], r.processing_level)}
                  </p>
                )}
                {r.processing_level !== "list" && (fileCounts?.[r.id]?.waiting ?? 0) > 0 && workload && (
                  <p className="text-xs text-amber-200">{stateLine(workload)}</p>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={locked}
                  onClick={() => handleToggleRoot(r, { enabled: !r.enabled })}
                  className="rounded-lg border border-white/10 bg-white/4 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-white/8 disabled:opacity-50"
                >
                  {r.enabled ? "Pause" : "Resume"}
                </button>
                <button
                  type="button"
                  disabled={locked}
                  onClick={() => handleToggleRoot(r, { use_polling: !r.use_polling })}
                  className="rounded-lg border border-white/10 bg-white/4 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-white/8 disabled:opacity-50"
                >
                  {r.use_polling ? "Polling: On" : "Polling: Off"}
                </button>
                <button
                  type="button"
                  disabled={locked}
                  onClick={() => handleReconcile(r.id)}
                  className="rounded-lg border border-white/15 bg-white/6 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/10 disabled:opacity-50"
                >
                  {busyId === r.id ? "Scanning..." : "Scan now"}
                </button>
                <button
                  type="button"
                  aria-expanded={settingsOpenId === r.id}
                  onClick={() => setSettingsOpenId(settingsOpenId === r.id ? null : r.id)}
                  className="rounded-lg border border-white/10 bg-white/4 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-white/8"
                >
                  Settings
                </button>
                <button
                  type="button"
                  disabled={locked}
                  onClick={() => handleDeleteRoot(r)}
                  className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
                >
                  Remove
                </button>
              </div>
              {settingsOpenId === r.id && (
                <RootSettings root={r} onSaved={reload} onMessage={setMessage} />
              )}
            </div>
          ))}
          {!rootsResult.data && (
            <p className="py-4 text-sm text-slate-400">
              {rootsResult.isError ? "Your folders could not be loaded." : "Loading your folders…"}
            </p>
          )}
          {rootsResult.data && roots.length === 0 && (
            <div className="flex items-center gap-2 py-4 text-sm text-slate-400">
              <AlertTriangle className="h-4 w-4 text-amber-400" /> No folders watched yet. Add a
              root above to begin indexing.
            </div>
          )}
        </div>
      </div>

      {/* Compact 3-Card Hero KPI Strip */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <div className="surface-card surface-card-interactive flex items-center justify-between gap-3 rounded-2xl p-4">
          <div className="min-w-0">
            <div className="font-mono text-[10px] font-semibold uppercase tracking-widest text-emerald-400">
              File check
            </div>
            <div className="mt-1 font-display text-2xl font-extrabold text-white tabular-nums">
              {figure(summary?.total_assets)}{" "}
              <span className="text-xs font-medium text-slate-400">files</span>
            </div>
            <div className="mt-0.5 font-mono text-[10px] text-slate-400 tabular-nums">
              {figure(summary?.linked_count)} linked ·{" "}
              <span className={summary?.missing_count ? "text-rose-400" : summary ? "text-emerald-400" : ""}>
                {figure(summary?.missing_count)} missing
              </span>
            </div>
          </div>
          <div className="relative flex h-16 w-16 shrink-0 items-center justify-center">
            <svg className="h-16 w-16 -rotate-90" viewBox="0 0 84 84">
              <circle
                cx="42"
                cy="42"
                r="36"
                fill="none"
                stroke="rgba(255,255,255,0.07)"
                strokeWidth="7"
              />
              <circle
                cx="42"
                cy="42"
                r="36"
                fill="none"
                stroke="#10b981"
                strokeWidth="7"
                strokeLinecap="round"
                strokeDasharray={ringDash}
                strokeDashoffset={ringOffset.toFixed(1)}
              />
            </svg>
            <div className="absolute font-display text-xs font-bold text-white tabular-nums">
              {summary ? `${healthPct}%` : "–"}
            </div>
          </div>
        </div>

        <div className="surface-card surface-card-interactive flex flex-col justify-between rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[10px] font-semibold uppercase tracking-widest text-sky-400">
              Reclaimable Disk
            </span>
            <HardDrive className="h-3.5 w-3.5 text-sky-400" />
          </div>
          <div className="mt-1 font-display text-2xl font-extrabold text-white tabular-nums">
            {summary ? formatBytes(summary.reclaimable_bytes) : "–"}
          </div>
          <div className="mt-1 flex items-center justify-between font-mono text-[10px]">
            <span className="text-slate-400">
              {figure(summary?.open_duplicate_groups)} groups of copies
            </span>
            {onNavigate && modules.isOn("duplicates") && (
              <button
                type="button"
                onClick={() => onNavigate("duplicates")}
                className="inline-flex items-center gap-1 font-sans font-medium text-sky-400 hover:text-sky-300"
              >
                Resolve <ArrowRight className="h-3 w-3" />
              </button>
            )}
          </div>
        </div>

        <div className="surface-card surface-card-interactive flex flex-col justify-between rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[10px] font-semibold uppercase tracking-widest text-violet-400">
              Waiting for your OK
            </span>
            <Zap className="h-3.5 w-3.5 text-amber-400" />
          </div>
          <div className="mt-1 font-display text-2xl font-extrabold text-white tabular-nums">
            {figure(summary?.pending_proposals)}{" "}
            <span className="text-xs font-medium text-slate-400">approvals</span>
          </div>
          <div className="mt-1 flex items-center justify-between font-mono text-[10px]">
            <span className="text-slate-400">
              {figure(summary?.inbox_count)} inbox · {figure(summary?.quarantined_count)} quarantined
            </span>
            {onNavigate && (
              <button
                type="button"
                onClick={() => onNavigate("inbox")}
                className="inline-flex items-center gap-1 font-sans font-medium text-violet-300 hover:text-violet-200"
              >
                Triage <ArrowRight className="h-3 w-3" />
              </button>
            )}
          </div>
        </div>
      </div>

      {/* System Alerts & Crash Log */}
      <SystemAlertsPanel />

      {/* Drives, ingestion, backups & live file activity */}
      <SystemOverviewCards events={liveEvents} onNavigate={onNavigate} />

      {/* Hardware & Spend Row */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="surface-card rounded-2xl p-5">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 font-medium text-white">
              <Cpu className="h-5 w-5 text-emerald-400" />
              <span>Local AI</span>
            </div>
            <span className="rounded-full border border-white/10 bg-white/4 px-2.5 py-0.5 font-mono text-xs text-slate-300">
              {gpu?.device_name ?? (gpuResult.isError ? "Unknown" : "Checking...")}
            </span>
          </div>
          <div className="mt-4">
            <div className="flex justify-between font-mono text-xs text-slate-400 tabular-nums">
              <span>Graphics card memory</span>
              <span>
                {gpu ? `${gpu.vram_used_mb} / ${gpu.vram_total_mb} MB (${vramPct}%)` : "–"}
              </span>
            </div>
            <div className="mt-1.5 h-2 overflow-hidden rounded-full bg-slate-900 ring-1 ring-white/5">
              <div
                className="h-full bg-linear-to-r/srgb from-teal-400 to-violet-500 transition-all"
                style={{ width: `${vramPct}%` }}
              />
            </div>
            <p className="mt-3 text-xs text-slate-400">
              Loaded models:{" "}
              {!gpu ? "–" : gpu.loaded_models.length ? gpu.loaded_models.join(", ") : "Idle (unloaded)"}
            </p>
          </div>
        </div>

        <div className="surface-card rounded-2xl p-5">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 font-medium text-white">
              <DollarSign className="h-5 w-5 text-sky-400" />
              <span>Daily Cloud Spend Guard (DeepSeek + Claude)</span>
            </div>
            <span className="font-mono text-xs text-slate-300 tabular-nums">
              {usage ? `$${usage.today_spend_usd.toFixed(4)} / $${usage.daily_cap_usd.toFixed(2)}` : "–"}
            </span>
          </div>
          <div className="mt-4">
            <div className="h-2 overflow-hidden rounded-full bg-slate-900 ring-1 ring-white/5">
              <div
                className="h-full bg-linear-to-r/srgb from-violet-500 to-teal-400 transition-all"
                style={{ width: `${spendPct}%` }}
              />
            </div>
            <p className="mt-3 text-xs text-slate-400">
              Remaining budget today: {usage ? `$${usage.remaining_usd.toFixed(4)}` : "–"} — falls back to
              local GPU automatically if reached.
            </p>
          </div>
        </div>
      </div>

      {/* Project Backup Health + Personal Expiry Alerts */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        {modules.ready && modules.isOn("timeline") && <ProjectHealthPanel />}
        {modules.ready && modules.isOn("expiry-dates") && <RenewalAlertsPanel />}
      </div>

      {modules.ready && modules.isOn("sorting") && <AccuracyPanel />}

      <WorkloadPanel />

    </div>
  );
}
