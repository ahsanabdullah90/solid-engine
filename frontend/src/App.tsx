import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Archive,
  DatabaseBackup,
  HardDrive,
  History,
  CloudCog,
  Command,
  CopyCheck,
  Cpu,
  FolderKanban,
  Gauge,
  Inbox,
  LayoutDashboard,
  Lock,
  Menu,
  MessageSquare,
  Radar,
  Search,
  Sparkles,
  ToggleRight,
  Upload,
  X,
} from "lucide-react";
import { api, ApiError, errorMessage, Project } from "./api/client";
import { useLiveRefresh } from "./api/liveEvents";
import {
  askAgain,
  consentQuery,
  gpuStatusQuery,
  healthQuery,
  incidentsQuery,
  projectsQuery,
  summaryQuery,
  usageTodayQuery,
} from "./api/queries";
import { createQueryClient } from "./api/queryClient";
import AuditDrawer from "./components/AuditDrawer";
import { CloudReconciliationPanel } from "./components/CloudReconciliationPanel";
import CommandPalette from "./components/CommandPalette";
import DropFileModal from "./components/DropFileModal";
import ErrorBoundary from "./components/ErrorBoundary";
import LiveToastFeed, { LiveEvent } from "./components/LiveToastFeed";
import NotRunning from "./components/NotRunning";
import { PersonalVaultPanel } from "./components/PersonalVaultPanel";
import ProjectChatDrawer from "./components/ProjectChatDrawer";
import StorageQuarantinePanel from "./components/StorageQuarantinePanel";
import SwitchedOffNotice from "./components/SwitchedOffNotice";
import { AppView, ModulesContext, useModulesQuery } from "./components/useModules";
import BackupsPage from "./pages/BackupsPage";
import DashboardPage from "./pages/DashboardPage";
import DrivesPage from "./pages/DrivesPage";
import DuplicatesPage from "./pages/DuplicatesPage";
import FeaturesPage from "./pages/FeaturesPage";
import GpuPipelinePage from "./pages/GpuPipelinePage";
import HubPage from "./pages/HubPage";
import InboxAuditPage from "./pages/InboxAuditPage";
import SystemCheckPage from "./pages/SystemCheckPage";

const VIEW_META: Record<AppView, [string, string]> = {
  dashboard: [
    "Command Center",
    "Local-first telemetry, hardware lock status, backups & renewal intelligence",
  ],
  hub: [
    "Projects & Hub",
    "Hybrid pgvector search, project timelines, categories & inbox triage",
  ],
  inbox: [
    "Inbox, Smart Rules & Audit",
    "LangGraph HITL approvals, dry-run rule simulation & one-click rollback",
  ],
  duplicates: [
    "Duplicates & Side-by-Side Diff",
    "Exact SHA-256, pgvector near-text & pHash image inspection before quarantine",
  ],
  cloud: [
    "Cloud Reconciliation & Safe Offload",
    "Checksum-verify physical drives against Google Drive / rclone before freeing space",
  ],
  vault: [
    "Encrypted Personal Vault",
    "RAM-only passphrases & chunked AES-256-GCM / age protection for local_only folders",
  ],
  quarantine: [
    "Quarantine & Storage Analytics",
    "Reversible .solid_quarantine/ vault with guarded PERMANENTLY_PURGE confirmation",
  ],
  drives: ["Drives & Fleet", "Every local drive and cloud remote, index freshness, safe eject & SHA-256 integrity sweeps"],
  gpu: ["AI & GPU Pipeline", "VRAM budget, vision-model load/evict, local job queue, Privacy Gate & daily spend guard"],
  backups: ["Backups & Restore", "3-2-1 snapshot history, restore drills & editable automated schedules"],
  system: ["System Check", "What this computer can run, and the level each module works at"],
  features: ["Features", "Switch each feature on or off. Nothing is deleted when one is off."],
};

const TAB_BY_KEY: Record<string, AppView> = {
  "1": "dashboard",
  "2": "hub",
  "3": "inbox",
  "4": "duplicates",
  "5": "cloud",
  "6": "vault",
  "7": "quarantine",
  "8": "drives",
  "9": "gpu",
  "0": "backups",
};

interface SearchHitSummary {
  asset_id: string;
  filename: string;
  full_path: string;
  status: string;
  score: number;
  preview: string | null;
}

/** One empty list, so the command palette is not rebuilt on every render while there is no answer. */
const NO_PROJECTS: Project[] = [];

export default function App() {
  const [queryClient] = useState(createQueryClient);
  return (
    <QueryClientProvider client={queryClient}>
      <ControlCenter />
    </QueryClientProvider>
  );
}

/** The health, the alerts and the figures in the frame are asked again this often. */
const STATUS_EVERY_MS = 30_000;

function ControlCenter() {
  const client = useQueryClient();
  const live = useLiveRefresh(client);
  const [tab, setTab] = useState<AppView>("dashboard");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const [auditOpen, setAuditOpen] = useState(false);
  const [dropOpen, setDropOpen] = useState(false);
  const [liveEvents, setLiveEvents] = useState<LiveEvent[]>([]);
  const [testingVlm, setTestingVlm] = useState(false);

  const [bannerDismissed, setBannerDismissed] = useState<boolean>(false);

  const poll = { refetchInterval: STATUS_EVERY_MS };
  const healthResult = useQuery({
    ...healthQuery,
    // While it does not answer, ask often: the page should come back soon after the app does.
    refetchInterval: (query) => (query.state.status === "error" ? 5_000 : STATUS_EVERY_MS),
  });
  const computer = healthResult.data?.computer ?? "";
  // An error the server sent is an answer. No answer at all means the app is not running.
  const appGone = healthResult.isError && !(healthResult.error instanceof ApiError);
  const wasGone = useRef(false);
  useEffect(() => {
    if (wasGone.current && !appGone) void client.invalidateQueries(); // nothing old stays on screen
    wasGone.current = appGone;
  }, [appGone, client]);
  useEffect(() => {
    if (computer) document.title = `${computer} · Solid Engine`;
  }, [computer]);
  const incidentsResult = useQuery({ ...incidentsQuery, ...poll });
  const summary = useQuery({ ...summaryQuery, ...poll }).data;
  const gpu = useQuery({ ...gpuStatusQuery, ...poll }).data;
  const usage = useQuery({ ...usageTodayQuery, ...poll }).data;
  const projects = useQuery({ ...projectsQuery, ...poll }).data ?? NO_PROJECTS;
  const consentPending = useQuery(consentQuery).data ?? 0; // a failed question keeps the last count
  const health = healthResult.isError ? "offline" : (healthResult.data?.status ?? "checking");
  const incidentCount = (incidentsResult.data ?? []).filter(
    (i) => i.severity === "ERROR" || i.severity === "CRITICAL"
  ).length;
  // A banner that was closed comes back with the next answer that still has something to say.
  useEffect(() => {
    if (incidentCount > 0) setBannerDismissed(false);
  }, [incidentCount, incidentsResult.dataUpdatedAt]);
  // The sidebar badge. The Vault screen refreshes it with its own status after a lock or unlock.
  const vaultStatus = useQuery({
    queryKey: ["vault", "status", "badge"],
    queryFn: () => api.vaultStatus(),
    refetchInterval: 30_000,
  }).data;

  const [quickSearch, setQuickSearch] = useState("");
  const [searchDropdownOpen, setSearchDropdownOpen] = useState(false);
  const [quickHits, setQuickHits] = useState<SearchHitSummary[]>([]);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [scanningRoots, setScanningRoots] = useState(false);
  const [scanNotice, setScanNotice] = useState<string | null>(null);

  const selectTab = useCallback((next: AppView) => {
    setTab(next);
    setSidebarOpen(false);
    setSearchDropdownOpen(false);
  }, []);

  const features = useModulesQuery();
  const modules = useMemo(() => ({ ...features, openFeatures: () => selectTab("features") }), [features, selectTab]);
  const chatOn = modules.isOn("chat");
  const duplicatesOn = modules.isOn("duplicates");
  const cloudOn = modules.isOn("cloud-storage");
  useEffect(() => {
    if (!chatOn) setChatOpen(false);
  }, [chatOn]);

  const handleQuickScan = useCallback(async () => {
    setScanningRoots(true);
    setScanNotice(null);
    try {
      const roots = await api.listRoots();
      const activeRoots = roots.filter((r) => r.enabled);
      if (activeRoots.length === 0) {
        setScanNotice("No enabled watched folders configured yet.");
        return;
      }
      const scans = await Promise.all(activeRoots.map((r) => api.reconcileRoot(r.id)));
      const blocked = scans.filter((scan) => scan.stats?.blocked).length;
      const busy = scans.filter((scan) => scan.stats?.already_running).length;
      const done = activeRoots.length - blocked - busy;
      setScanNotice(
        `Scanned ${done} watched folder${done === 1 ? "" : "s"}.` +
          (busy ? ` ${busy} already being scanned.` : "") +
          (blocked ? ` ${blocked} could not be scanned: see the alerts on Command Center.` : "")
      );
    } catch (err) {
      setScanNotice(`Quick scan failed: ${errorMessage(err)}`);
    } finally {
      setScanningRoots(false);
      await askAgain(client);
    }
  }, [client]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((prev) => !prev);
        return;
      }
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (!e.metaKey && !e.ctrlKey && !e.altKey && TAB_BY_KEY[e.key]) {
        selectTab(TAB_BY_KEY[e.key]);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectTab]);

  const handleLiveEvent = useCallback(
    (event: LiveEvent) => {
      setLiveEvents((prev) => [event, ...prev].slice(0, 40));
      live.onEvent(event.type);
      // The badge does not wait for the batch: someone is being asked for an OK.
      if (event.type === "CLOUD_CONSENT_NEEDED") void client.invalidateQueries({ queryKey: ["consent"] });
    },
    [live, client]
  );

  const handleTestVlm = useCallback(async () => {
    setTestingVlm(true);
    setScanNotice(null);
    try {
      const status = await api.loadVlm();
      setScanNotice(status.loaded ? `Vision model ${status.model} is loaded and answering.` : `Vision model ${status.model} did not load.`);
    } catch (err) {
      setScanNotice(`Vision model test failed: ${errorMessage(err)}`);
    } finally {
      setTestingVlm(false);
      void askAgain(client);
    }
  }, [client]);

  const handleTopSearchSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!quickSearch.trim()) {
      setSearchDropdownOpen(false);
      setQuickHits([]);
      return;
    }
    setSearchError(null);
    try {
      const hits = await api.hybridSearch(quickSearch.trim());
      setQuickHits(hits.slice(0, 6));
    } catch (err) {
      setQuickHits([]);
      setSearchError(errorMessage(err));
    }
    setSearchDropdownOpen(true);
  };

  const cpuCloudMode = gpu !== undefined && !gpu.enabled;
  // No graphics-card figures means "Processor only": never invent a card or a VRAM size.
  const hasVram = gpu !== undefined && gpu.vram_total_mb > 0;
  const vramTotalGb = gpu && gpu.vram_total_mb > 0 ? gpu.vram_total_mb / 1024 : 0;
  const vramUsedGb = gpu ? gpu.vram_used_mb / 1024 : 0;
  const vramPct =
    gpu && gpu.vram_total_mb > 0 ? Math.min(100, Math.round((gpu.vram_used_mb / gpu.vram_total_mb) * 100)) : 0;
  const spendPct =
    usage && usage.daily_cap_usd > 0
      ? Math.min(100, Math.round((usage.today_spend_usd / usage.daily_cap_usd) * 100))
      : 0;

  const [pageTitle, pageSubtitle] = VIEW_META[tab];
  const showBanner =
    !bannerDismissed && ((health !== "checking" && health !== "ok") || incidentCount > 0);

  const daemonLabel =
    health === "ok" ? "DAEMON ONLINE" : health === "checking" ? "CHECKING..." : health.toUpperCase();
  const daemonColor =
    health === "ok"
      ? "text-emerald-400"
      : health === "degraded"
        ? "text-amber-400"
        : health === "checking"
          ? "text-slate-400"
          : "text-rose-400";

  return (
    <ModulesContext.Provider value={modules}>
    <ErrorBoundary>
      {appGone && <NotRunning computer={computer || "this computer"} />}
      <div className="flex min-h-screen w-full overflow-x-hidden text-slate-200 lg:h-screen lg:overflow-hidden">
        {sidebarOpen && (
          <div
            onClick={() => setSidebarOpen(false)}
            className="fixed inset-0 z-30 bg-black/75 backdrop-blur-xs lg:hidden"
          />
        )}

        {/* Left Navigation Rail */}
        <aside
          className={`fixed inset-y-0 left-0 z-40 flex w-[248px] shrink-0 flex-col border-r border-white/[0.07] bg-[#080b12]/95 backdrop-blur-xl transition-transform duration-200 lg:static lg:h-screen lg:translate-x-0 ${
            sidebarOpen ? "translate-x-0" : "-translate-x-full"
          }`}
        >
          <div className="flex items-center justify-between px-4 py-3">
            <div className="flex items-center gap-3">
              <div className="relative h-10 w-10 shrink-0 overflow-hidden rounded-[10px] bg-[#060910] shadow-[0_6px_18px_-6px_rgba(139,92,246,0.4)]">
                <img src="/logo.webp" alt="Solid Engine logo" className="h-full w-full object-cover" />
              </div>
              <div>
                <div className="font-display text-sm font-bold tracking-tight text-white">
                  Solid Engine
                </div>
                {computer && (
                  <div className="max-w-[140px] truncate text-[11px] text-slate-300" title="This computer">
                    {computer}
                  </div>
                )}
                <div className={`flex items-center gap-1.5 font-mono text-[10px] ${daemonColor}`}>
                  <span
                    className={`relative inline-block h-1.5 w-1.5 rounded-full ${
                      health === "ok"
                        ? "live-dot bg-emerald-400"
                        : health === "degraded"
                          ? "bg-amber-400"
                          : "bg-rose-500"
                    }`}
                  />
                  <span>{daemonLabel}</span>
                </div>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setSidebarOpen(false)}
              className="rounded-lg p-1.5 text-slate-400 hover:bg-white/5 hover:text-white lg:hidden"
              aria-label="Close sidebar"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          {/* Command Palette Trigger */}
          <div className="px-3 pb-3">
            <button
              type="button"
              onClick={() => setCmdOpen(true)}
              className="flex w-full items-center justify-between rounded-xl border border-white/8 bg-white/3 px-3 py-2 text-xs text-slate-400 transition hover:border-indigo-500/40 hover:bg-white/5 hover:text-slate-200"
            >
              <span className="flex items-center gap-2">
                <Command className="h-3.5 w-3.5 text-indigo-400" />
                Command Palette
              </span>
              <span className="kbd-key">⌘K</span>
            </button>
          </div>

          <nav className="flex-1 space-y-4 overflow-y-auto px-3 py-1 scrollbar-thin" aria-label="Workspace navigation">
            <div>
              <div className="mb-1.5 px-2.5 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-500">
                Workspace
              </div>
              <div className="space-y-0.5">
                <button
                  type="button"
                  onClick={() => selectTab("dashboard")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "dashboard" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <LayoutDashboard className="h-4 w-4 text-indigo-400" />
                    Command Center
                  </span>
                  {incidentCount > 0 ? (
                    <span className="rounded-md bg-rose-500 px-1.5 py-0.5 font-mono text-[10px] font-bold text-white">
                      {incidentCount}
                    </span>
                  ) : (
                    <span className="kbd-key">1</span>
                  )}
                </button>

                <button
                  type="button"
                  onClick={() => selectTab("hub")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "hub" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <FolderKanban className="h-4 w-4 text-sky-400" />
                    Projects &amp; Hub
                  </span>
                  <span className="rounded-md bg-white/6 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 tabular-nums">
                    {summary?.total_projects ?? "–"}
                  </span>
                </button>

                <button
                  type="button"
                  onClick={() => selectTab("inbox")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "inbox" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Inbox className="h-4 w-4 text-violet-400" />
                    Inbox &amp; Smart Rules
                  </span>
                  <span className="flex items-center gap-1">
                    {consentPending > 0 && (
                      <span
                        data-testid="consent-badge"
                        title="Files waiting for your OK before they go to the cloud"
                        className="inline-flex items-center gap-1 rounded-md bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] text-amber-300 tabular-nums"
                      >
                        <AlertTriangle className="h-3 w-3" />
                        {consentPending}
                      </span>
                    )}
                    <span className="rounded-md bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300 tabular-nums">
                      {summary?.pending_proposals ?? "–"}
                    </span>
                  </span>
                </button>
              </div>
            </div>

            <div>
              <div className="mb-1.5 px-2.5 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-500">
                Guardian &amp; Storage
              </div>
              <div className="space-y-0.5">
                {duplicatesOn && (
                <button
                  type="button"
                  onClick={() => selectTab("duplicates")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "duplicates" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <CopyCheck className="h-4 w-4 text-amber-400" />
                    Duplicates &amp; Diff
                  </span>
                  <span className="rounded-md bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] text-amber-300 tabular-nums">
                    {summary?.open_duplicate_groups ?? "–"}
                  </span>
                </button>
                )}

                {cloudOn && (
                <button
                  type="button"
                  onClick={() => selectTab("cloud")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "cloud" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <CloudCog className="h-4 w-4 text-emerald-400" />
                    Cloud Offload
                  </span>
                  <span className="kbd-key">5</span>
                </button>
                )}

                <button
                  type="button"
                  onClick={() => selectTab("vault")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "vault" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Lock className="h-4 w-4 text-rose-400" />
                    Personal Vault
                  </span>
                  <span
                    className={`rounded-md px-1.5 py-0.5 font-mono text-[10px] tabular-nums ${
                      vaultStatus?.unlocked
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-amber-500/20 text-amber-300"
                    }`}
                  >
                    {vaultStatus?.unlocked
                      ? `${Math.max(1, Math.ceil(vaultStatus.seconds_remaining / 60))}m`
                      : "Locked"}
                  </span>
                </button>

                <button
                  type="button"
                  onClick={() => selectTab("quarantine")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "quarantine" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Archive className="h-4 w-4 text-slate-400" />
                    Quarantine &amp; Space
                  </span>
                  <span className="rounded-md bg-white/6 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 tabular-nums">
                    {summary?.quarantined_count ?? "–"}
                  </span>
                </button>
              </div>
            </div>
            <div>
              <div className="mb-1.5 px-2.5 font-mono text-[10px] font-semibold uppercase tracking-widest text-slate-500">
                System &amp; Engine
              </div>
              <div className="space-y-0.5">
                <button
                  type="button"
                  onClick={() => selectTab("drives")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "drives" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <HardDrive className="h-4 w-4 text-teal-400" />
                    Drives &amp; Fleet
                  </span>
                  <span className="kbd-key">8</span>
                </button>                <button
                  type="button"
                  onClick={() => selectTab("gpu")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "gpu" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Cpu className="h-4 w-4 text-emerald-400" />
                    AI &amp; GPU Pipeline
                  </span>
                  <span className="kbd-key">9</span>
                </button>                <button
                  type="button"
                  onClick={() => selectTab("backups")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "backups" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <DatabaseBackup className="h-4 w-4 text-sky-400" />
                    Backups &amp; Restore
                  </span>
                  <span className="kbd-key">0</span>
                </button>
                <button
                  type="button"
                  onClick={() => selectTab("system")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "system" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Gauge className="h-4 w-4 text-amber-400" />
                    System Check
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => selectTab("features")}
                  className={`nav-item flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-[13px] font-medium text-slate-300 ${
                    tab === "features" ? "active" : ""
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <ToggleRight className="h-4 w-4 text-emerald-400" />
                    Features
                  </span>
                </button>              </div>
            </div>
          </nav>
          {/* Hardware Telemetry Pod */}
          <div className="m-2.5 rounded-xl border border-white/[0.07] bg-white/2.5 p-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 font-medium text-slate-200">
                <Cpu className="h-3.5 w-3.5 text-emerald-400" />
                <span className="truncate">
                  {!gpu
                    ? "Hardware not known yet"
                    : cpuCloudMode
                      ? "CPU + Cloud Mode"
                      : hasVram
                        ? gpu.device_name || "Graphics card"
                        : "Processor only"}
                </span>
              </span>
              <span className="shrink-0 rounded-full bg-emerald-500/15 px-2 py-0.5 font-mono text-[10px] text-emerald-300">
                {!gpu ? "–" : cpuCloudMode || !hasVram ? "CPU" : gpu.loaded_models.length ? gpu.loaded_models[0] : "Idle"}
              </span>
            </div>
            {!cpuCloudMode && hasVram && (
              <>
                <div className="mt-2.5 h-2 w-full overflow-hidden rounded-full bg-slate-900 ring-1 ring-white/5">
                  <div
                    className="h-full bg-linear-to-r/srgb from-teal-400 to-violet-500 transition-all duration-500"
                    style={{ width: `${vramPct}%` }}
                  />
                </div>
                <div className="mt-1.5 flex items-center justify-between font-mono text-[10px] text-slate-400 tabular-nums">
                  <span>
                    {vramUsedGb.toFixed(1)} / {vramTotalGb.toFixed(1)} GB VRAM
                  </span>
                  <span>{vramPct}%</span>
                </div>
              </>
            )}

            <div className="mt-3 border-t border-white/6 pt-2.5">
              <div className="flex items-center justify-between text-[11px]">
                <span className="text-slate-400">Cloud Spend Guard</span>
                <span className="font-mono font-medium text-slate-200 tabular-nums">
                  {usage ? `$${usage.today_spend_usd.toFixed(2)} / $${usage.daily_cap_usd.toFixed(2)}` : "–"}
                </span>
              </div>
              <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-900">
                <div
                  className="h-full rounded-full bg-linear-to-r/srgb from-violet-500 to-teal-400 transition-all duration-300"
                  style={{ width: `${spendPct}%` }}
                />
              </div>
            </div>

            <button
              type="button"
              hidden={!chatOn}
              onClick={() => setChatOpen(true)}
              className="mt-3 flex w-full items-center justify-center gap-2 rounded-lg border border-indigo-400/30 bg-indigo-500/15 px-3 py-1.5 text-xs font-medium text-indigo-200 transition hover:bg-indigo-500/25"
            >
              <MessageSquare className="h-3.5 w-3.5" /> Ask Your Projects
            </button>
            {!cpuCloudMode && (
              <button
                type="button"
                disabled={testingVlm}
                onClick={handleTestVlm}
                className="mt-1.5 flex w-full items-center justify-center gap-2 rounded-lg border border-emerald-400/25 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-200 transition hover:bg-emerald-500/20 disabled:opacity-50"
              >
                <Sparkles className="h-3.5 w-3.5" /> {testingVlm ? "Loading vision model…" : "Test VLM"}
              </button>
            )}
          </div>
        </aside>

        {/* Main Column */}
        <div className="flex min-w-0 flex-1 flex-col lg:h-screen lg:overflow-hidden">
          <header className="sticky top-0 z-20 flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-white/[0.07] bg-[#05070b]/85 px-4 py-2.5 backdrop-blur-xl lg:px-6">
            <div className="flex items-center gap-3">
              <button
                type="button"
                onClick={() => setSidebarOpen(true)}
                className="rounded-xl border border-white/10 bg-white/5 p-2 text-slate-300 hover:bg-white/10 lg:hidden"
                aria-label="Open menu"
              >
                <Menu className="h-4 w-4" />
              </button>
              <div>
                <div className="flex items-center gap-2">
                  <h1 className="font-display text-base font-bold tracking-tight text-white sm:text-lg">
                    {pageTitle}
                  </h1>
                  <span className="hidden rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-300 md:inline-flex">
                    ZERO-LOSS MODE
                  </span>
                </div>
                <p className="hidden text-xs text-slate-400 sm:block">{pageSubtitle}</p>
              </div>
            </div>

            <div className="flex flex-1 items-center justify-end gap-2 sm:flex-initial">
              <form
                onSubmit={handleTopSearchSubmit}
                hidden={!modules.isOn("search")}
                className="relative w-full max-w-[260px]"
              >
                <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-400" />
                <input
                  type="text"
                  value={quickSearch}
                  onChange={(e) => {
                    setQuickSearch(e.target.value);
                    if (!e.target.value.trim()) setSearchDropdownOpen(false);
                  }}
                  placeholder="Quick search assets..."
                  className="w-full rounded-xl border border-white/9 bg-white/3 py-2 pl-9 pr-3 text-xs text-slate-100 placeholder-slate-500 transition focus:border-indigo-500/60 focus:bg-white/5 focus:outline-hidden"
                />
                {searchDropdownOpen && (
                  <div className="absolute right-0 top-11 z-50 w-80 max-w-[92vw] rounded-2xl border border-white/10 bg-[#0d121e]/95 p-2 shadow-2xl backdrop-blur-xl">
                    <div className="mb-1 flex items-center justify-between px-2 py-1 text-[10px] font-mono uppercase text-slate-400">
                      <span>Search Results ({quickHits.length})</span>
                      <button
                        type="button"
                        onClick={() => setSearchDropdownOpen(false)}
                        className="text-slate-400 hover:text-white"
                      >
                        Close
                      </button>
                    </div>
                    {searchError ? (
                      <div role="alert" className="px-2 py-3 text-xs text-rose-300">
                        Search failed ({searchError}).
                      </div>
                    ) : quickHits.length === 0 ? (
                      <div className="px-2 py-3 text-xs text-slate-400">No matching files found.</div>
                    ) : (
                      quickHits.map((hit) => (
                        <button
                          key={hit.asset_id}
                          type="button"
                          onClick={() => selectTab("hub")}
                          className="block w-full rounded-xl px-2.5 py-2 text-left text-xs hover:bg-white/5"
                        >
                          <div className="flex items-center justify-between">
                            <span className="truncate font-medium text-white">{hit.filename}</span>
                            <span className="ml-2 font-mono text-[10px] text-sky-300">
                              {hit.status}
                            </span>
                          </div>
                          <div className="truncate text-[10px] text-slate-400">{hit.full_path}</div>
                        </button>
                      ))
                    )}
                  </div>
                )}
              </form>

              <button
                type="button"
                hidden={!chatOn}
                onClick={() => setChatOpen(true)}
                className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl border border-white/10 bg-white/4 px-3 py-2 text-xs font-medium text-slate-200 transition hover:border-indigo-400/40 hover:bg-white/8 md:inline-flex"
              >
                <MessageSquare className="h-3.5 w-3.5 text-indigo-400" />
                <span>Ask Projects</span>
              </button>

              <button
                type="button"
                onClick={() => setAuditOpen(true)}
                className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl border border-white/10 bg-white/4 px-3 py-2 text-xs font-medium text-slate-200 transition hover:border-indigo-400/40 hover:bg-white/8 md:inline-flex"
              >
                <History className="h-3.5 w-3.5 text-indigo-400" />
                <span>Audit</span>
              </button>

              <button
                type="button"
                onClick={() => setDropOpen(true)}
                className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl border border-white/10 bg-white/4 px-3 py-2 text-xs font-medium text-slate-200 transition hover:border-violet-400/40 hover:bg-white/8 sm:inline-flex"
              >
                <Upload className="h-3.5 w-3.5 text-violet-400" />
                <span>Drop Files</span>
              </button>

              <button
                type="button"
                disabled={scanningRoots}
                onClick={handleQuickScan}
                className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl bg-linear-to-r/srgb from-violet-600 to-indigo-600 px-3.5 py-2 text-xs font-semibold text-white shadow-lg shadow-violet-950/60 ring-1 ring-white/15 transition hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50"
              >
                <Radar className="h-3.5 w-3.5" />
                <span>{scanningRoots ? "Scanning..." : "Quick Scan"}</span>
              </button>
            </div>
          </header>

          <main className="w-full flex-1 overflow-y-auto p-4 scrollbar-thin lg:p-6">
            <div className="mx-auto max-w-7xl space-y-4">
              {showBanner && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-200">
                  <div className="flex items-center gap-2.5">
                    <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
                    <span>
                      {health !== "ok"
                        ? `System status is ${health}. Check Command Center alerts or .solid_cache/logs/crash_report.jsonl.`
                        : `${incidentCount} unresolved system incident${incidentCount === 1 ? "" : "s"} require attention.`}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    {tab !== "dashboard" && (
                      <button
                        type="button"
                        onClick={() => selectTab("dashboard")}
                        className="rounded-lg bg-rose-500/20 px-3 py-1 text-xs font-medium text-rose-100 hover:bg-rose-500/30"
                      >
                        View Alerts
                      </button>
                    )}
                    <button
                      type="button"
                      aria-label="Dismiss alert banner"
                      onClick={() => setBannerDismissed(true)}
                      className="rounded-sm p-1 text-rose-300 hover:bg-rose-500/20"
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>
                </div>
              )}

              {scanNotice && (
                <div className="flex items-center justify-between rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">
                  <span>{scanNotice}</span>
                  <button
                    type="button"
                    onClick={() => setScanNotice(null)}
                    className="text-indigo-300 hover:text-white"
                  >
                    Dismiss
                  </button>
                </div>
              )}

              {tab === "dashboard" && <DashboardPage onNavigate={selectTab} liveEvents={liveEvents} />}
              {tab === "hub" && <HubPage />}
              {tab === "inbox" && <InboxAuditPage />}
              {tab === "duplicates" &&
                modules.ready &&
                (duplicatesOn ? <DuplicatesPage /> : <SwitchedOffNotice detail="Files are not compared for duplicates." />)}
              {tab === "cloud" &&
                modules.ready &&
                (cloudOn ? <CloudReconciliationPanel /> : <SwitchedOffNotice detail="Nothing is sent to or removed from your cloud drive." />)}
              {tab === "vault" && <PersonalVaultPanel />}
              {tab === "quarantine" && <StorageQuarantinePanel />}
              {tab === "drives" && <DrivesPage onNavigate={selectTab} />}
              {tab === "gpu" && <GpuPipelinePage />}
              {tab === "backups" && <BackupsPage />}
              {tab === "system" && <SystemCheckPage />}
              {tab === "features" && <FeaturesPage />}
            </div>
          </main>
        </div>

        <CommandPalette
          open={cmdOpen}
          onClose={() => setCmdOpen(false)}
          onSelectTab={selectTab}
          onOpenChat={() => setChatOpen(true)}
          onQuickScan={handleQuickScan}
          projects={projects}
        />
        <LiveToastFeed onEvent={handleLiveEvent} onConnection={live.onConnection} />
        <AuditDrawer open={auditOpen} onClose={() => setAuditOpen(false)} />
        <DropFileModal open={dropOpen} onClose={() => setDropOpen(false)} onDone={() => void askAgain(client)} />
        <ProjectChatDrawer open={chatOpen && chatOn} onClose={() => setChatOpen(false)} />
      </div>
    </ErrorBoundary>
    </ModulesContext.Provider>
  );
}
