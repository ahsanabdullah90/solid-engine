import type { components } from "./schema";

export type AppTab =
  | "dashboard"
  | "hub"
  | "inbox"
  | "duplicates"
  | "cloud"
  | "vault"
  | "quarantine"
  | "drives"
  | "gpu"
  | "backups"
  | "system";

export type ModuleLevel = components["schemas"]["ModuleReport"]["level"];

export type SystemRecommendation = components["schemas"]["Recommendation"];

export type SystemCheckReport = components["schemas"]["SystemCheckReport"];
export type AddonStatus = components["schemas"]["AddonStatus"];

export type MoveConflictPolicy =
  | "skip"
  | "rename_new"
  | "rename_existing"
  | "quarantine_existing";

export type SmartRule = components["schemas"]["SmartRuleRead"];
export type SimilarNames = components["schemas"]["SimilarNames"];
export type SimilarPair = components["schemas"]["SimilarPair"];

export interface RuleSimulationMatch {
  asset_id: string;
  filename: string;
  source_path: string;
  rule_id: string;
  rule_name: string;
  target_type: string;
  target_id: string;
  proposed_move_destination: string | null;
  resolved_destination?: string;
  has_conflict: boolean;
  conflict_resolution: string;
}

export interface RuleSimulationReport {
  dry_run: boolean;
  evaluated_assets: number;
  matched_count: number;
  conflict_policy: MoveConflictPolicy;
  matches: RuleSimulationMatch[];
}

export type MoveSet = components["schemas"]["MoveSetRead"];
export type RulesImportReport = components["schemas"]["RulesImportReport"];
export type MoveLine = components["schemas"]["MoveLineRead"];
export type VaultStatus = components["schemas"]["VaultStatus"];
export type VaultItem = components["schemas"]["VaultItemRow"];
export type VaultCandidate = components["schemas"]["VaultCandidateRow"];
export type VaultReadableCopies = components["schemas"]["ReadableCopies"];
export type VaultBackupCopy = components["schemas"]["BackupCopy"];

export type DashboardSummary = components["schemas"]["DashboardSummary"];

export type GpuStatus = components["schemas"]["GpuStatus"];

export type Relocation = components["schemas"]["Relocation"];
export type FolderToFind = components["schemas"]["FolderToFind"];
export type FolderMatch = components["schemas"]["FolderMatch"];
export type DailyUsage = components["schemas"]["DailyUsage"];

// The server stores the levels as text; only these are ever written.
export type WatchedRoot = Omit<components["schemas"]["WatchedRootRead"], "processing_level" | "folder_levels"> & {
  processing_level: ProcessingLevel;
  folder_levels: Record<string, SubfolderLevel>;
};

export type ProcessingLevel = "list" | "read" | "full";
export type SubfolderLevel = "skip" | ProcessingLevel;

export type WorkloadStatus = components["schemas"]["WorkloadStatus"];

export type ProposalDecisionResult = components["schemas"]["ProposalDecision"];
export type BatchDecisionResult = components["schemas"]["BatchDecision"];

export type Project = components["schemas"]["ProjectRead"];

export type Category = components["schemas"]["CategoryRead"];
export type ProjectNamingBody = components["schemas"]["ProjectNaming"];

export type Asset = components["schemas"]["AssetRow"];
export type AssetLink = components["schemas"]["AssetLinkRead"];

export type RenewalItem = components["schemas"]["RenewalRow"];
export type ExpiryCorrection = components["schemas"]["ExpiryCorrection"];
export type DuplicateMember = components["schemas"]["DuplicateMemberRead"];
export type DuplicateGroup = components["schemas"]["DuplicateGroupRead"];

// The payload differs by action; the server writes its texts as strings.
export type ActionProposal = Pick<
  components["schemas"]["ProposalRead"],
  "id" | "asset_id" | "action_type" | "reason" | "status" | "created_at"
> & { payload: Record<string, string> };
export type AuditLogEntry = components["schemas"]["AuditLogRead"];

export type SortingAccuracy = components["schemas"]["AccuracyReport"];
export type ProjectHealthReport = components["schemas"]["ProjectHealthReport"];
export type ProjectHealthAlert = components["schemas"]["HealthAlertRow"];
export type ProjectHealthItem = components["schemas"]["ProjectHealthRow"];

export type DiffPayload = components["schemas"]["TextDiff"];

export type RagCitation = components["schemas"]["Citation"];

/** A kept conversation and its turns (POST /api/chat/conversations and below). */
export interface Conversation {
  id: string;
  title: string;
  scope_type: "PROJECT" | "CATEGORY" | null;
  scope_id: string | null;
  private: boolean;
  updated_at: string;
}
export interface ConversationTurn {
  question: string;
  answer: string;
  method: string;
  note: string | null;
  citations: RagCitation[];
  forgotten: boolean;
}

export type CliAuditResult = components["schemas"]["CliAuditReport"];

export type RagAnswer = components["schemas"]["ChatAnswer"];
export type SearchHit = components["schemas"]["SearchHit"];
export type SearchFilters = components["schemas"]["SearchFilters"];
export type SavedSearch = components["schemas"]["SavedSearchRead"];
export type ProjectTimeline = components["schemas"]["ProjectTimeline"];
export type WeeklyDigest = components["schemas"]["WeeklyDigest"];

export type SystemIncident = components["schemas"]["Incident"];

/** The last hash check of a drive, as it was stored; empty until one has run. */
export interface VolumeVerifyReport {
  ok?: number;
  baselined?: number;
  changed?: number;
  corrupt?: number;
  missing?: number;
  checked_at?: string;
  corrupt_paths?: string[];
}

export type StorageVolume = components["schemas"]["Drive"] & { last_verify: VolumeVerifyReport };
export type VolumeRootStats = components["schemas"]["DriveRoot"];
export type StorageVolumeDetail = components["schemas"]["DriveDetail"] & { last_verify: VolumeVerifyReport };

export type StorageAnalytics = components["schemas"]["StorageAnalytics"];
export type CloudSyncState = components["schemas"]["CloudSyncState"];
export type CloudStatus = components["schemas"]["CloudStatus"];
export type NewComputerStatus = components["schemas"]["NewComputerStatus"];
export type NewComputerListing = components["schemas"]["NewComputerListing"];
export type CloudRecord = components["schemas"]["ReconciliationRecord"];
export type QuarantineQueue = components["schemas"]["QuarantineQueue"];
export type PurgePreview = components["schemas"]["PurgePreview"];
export type PurgeResult = components["schemas"]["PurgeResult"];

export type QueuedJobInfo = components["schemas"]["QueuedJob"];

export type GpuJobsReport = components["schemas"]["GpuJobsReport"];

export type VlmStatus = components["schemas"]["VlmStatus"];

export type RuntimeSetting = components["schemas"]["RuntimeSetting"];

export type RuntimeSettingKey =
  | "daily_api_spend_cap_usd"
  | "gpu_idle_unload_seconds"
  | "enable_local_gpu"
  | "private_categories_stay_local";
export type RuntimeSettings = components["schemas"]["RuntimeSettings"];

export type UsageBreakdown = components["schemas"]["UsageBreakdown"];

export type BackupSchedule = components["schemas"]["Schedule"];

export type RestoreTestReport = components["schemas"]["RestoreTestReport"];
export type DrillStatus = components["schemas"]["DrillStatus"];

export type BackupSnapshot = components["schemas"]["Snapshot"];

export type BackupMethod = components["schemas"]["Method"];

export type BackupSizes = components["schemas"]["Sizes"];

export type BackupPlaceSuggestions = components["schemas"]["PlaceSuggestions"];

export type BackupStatus = components["schemas"]["BackupStatus"];

export type IngestionDay = components["schemas"]["IngestionDay"];

export type WatcherStatus = components["schemas"]["WatcherStatus"];

export type ApiProviderId = "anthropic" | "deepseek";

export type ApiKeyProviderStatus = components["schemas"]["ApiKeyProviderStatus"];

export type ApiKeysStatus = components["schemas"]["ApiKeysStatus"];

export type ApiKeyTestResult = components["schemas"]["ApiKeyTestResult"];

export type DropResult = components["schemas"]["DropResult"];

/** Turn a FastAPI error body (`{"detail": ...}`) into a readable sentence. */
export function errorMessage(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err);
  try {
    const parsed = JSON.parse(raw) as { detail?: unknown };
    if (typeof parsed.detail === "string") return parsed.detail;
    if (Array.isArray(parsed.detail)) return "Some values are out of range.";
  } catch {
    // not JSON
  }
  return raw;
}

/**
 * A refused request. The message is the answer's text; `status` and `body` let a screen tell one
 * refusal from another.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly body: unknown;

  constructor(status: number, text: string, fallback: string) {
    super(text || fallback);
    this.status = status;
    try {
      this.body = JSON.parse(text);
    } catch {
      this.body = null;
    }
  }
}

/** The key of the switched-off module when that is why the request was refused, else null. */
export function switchedOffModule(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const module = (error.body as { module?: unknown } | null)?.module;
  return typeof module === "string" ? module : null;
}

/** The hash of the changed file, when that is why an undo was refused, else null. */
export function changedFileHash(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const sha = (error.body as { current_sha256?: unknown } | null)?.current_sha256;
  return typeof sha === "string" ? sha : null;
}

/** Where the file is now, when it was moved outside the app and that is why undo was refused. */
export function movedToPath(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const path = (error.body as { current_path?: unknown } | null)?.current_path;
  return typeof path === "string" ? path : null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    // After init: a call that adds a header of its own still says its body is JSON.
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new ApiError(res.status, text, `Request failed (${res.status})`);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

export function formatBytes(bytes: number): string {
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const idx = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** idx).toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

export const api = {
  health: () => request<{ status: string; database: string; pgvector: string; redis: string }>("/api/health"),
  sortingAccuracy: () => request<SortingAccuracy>("/api/sorting/accuracy"),
  applyProjectLimit: (projectId: string, limit: number) =>
    request<void>(`/api/sorting/projects/${projectId}/limit`, { method: "POST", body: JSON.stringify({ limit }) }),
  turnDownProjectLimit: (projectId: string) =>
    request<void>(`/api/sorting/projects/${projectId}/limit/not-now`, { method: "POST" }),
  projectHealth: () => request<ProjectHealthReport>("/api/health/projects"),
  stopStatus: () => request<{ available: boolean }>("/api/system/stop"),
  newComputer: () => request<NewComputerStatus>("/api/new-computer"),
  newComputerPlace: () => request<NewComputerListing>("/api/new-computer/place", { method: "POST" }),
  newComputerOpen: (backup: string, key: string) =>
    request<components["schemas"]["OpenedBackup"]>("/api/new-computer/open", {
      method: "POST",
      body: JSON.stringify({ backup, key }),
    }),
  newComputerLoad: (backup: string, copy_name: string) =>
    request<void>("/api/new-computer/load", { method: "POST", body: JSON.stringify({ backup, copy_name }) }),
  newComputerRemoveCopy: () => request<void>("/api/new-computer/remove-copy", { method: "POST" }),
  newComputerDismiss: () => request<void>("/api/new-computer/dismiss", { method: "POST" }),
  rootSyncWarnings: () => request<Record<string, string[]>>("/api/roots/sync-warnings"),
  rootFileCounts: () => request<Record<string, components["schemas"]["FolderCounts"]>>("/api/roots/file-counts"),
  similarNames: () => request<SimilarNames>("/api/names/similar"),
  namesAreDifferent: (a: string, b: string) =>
    request<void>("/api/names/similar/different", { method: "POST", body: JSON.stringify({ a, b }) }),
  pickFolder: () => request<components["schemas"]["ChosenFolder"]>("/api/folders/pick", { method: "POST" }),
  activity: (query: string) => request<components["schemas"]["ActivityPage"]>(`/api/activity?${query}`),
  sentRecords: (query: string) => request<components["schemas"]["SentRecordPage"]>(`/api/sent?${query}`),
  rootRelocations: () => request<Relocation[]>("/api/roots/relocations"),
  foldersToFind: () => request<FolderToFind[]>("/api/roots/to-find"),
  lookForFolder: (id: string, path: string) =>
    request<FolderMatch>(`/api/roots/${encodeURIComponent(id)}/find/look`, {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  takeUpFolder: (id: string, seen: components["schemas"]["Seen"]) =>
    request<components["schemas"]["FoundAgain"]>(`/api/roots/${encodeURIComponent(id)}/find`, {
      method: "POST",
      body: JSON.stringify(seen),
    }),
  relocateRoot: (id: string, new_path: string) =>
    request<components["schemas"]["Relocated"]>(`/api/roots/${encodeURIComponent(id)}/relocate`, {
      method: "POST",
      body: JSON.stringify({ new_path }),
    }),
  databasePlace: () => request<components["schemas"]["DatabasePlace"]>("/api/system/database-place"),
  keepDatabasePrivate: () =>
    request<components["schemas"]["MadePrivate"]>("/api/system/database-place/private", {
      method: "POST",
      headers: { "X-Solid-Confirm": "private" },
    }),
  systemCheck: (refresh = false) =>
    request<SystemCheckReport>(`/api/system/check${refresh ? "?refresh=true" : ""}`),
  addon: (key: string) => request<AddonStatus>(`/api/system/addons/${encodeURIComponent(key)}`),
  installAddon: (key: string) =>
    request<AddonStatus>(`/api/system/addons/${encodeURIComponent(key)}/install`, {
      method: "POST",
      headers: { "X-Solid-Confirm": "install" },
    }),
  stopAddon: (key: string) =>
    request<AddonStatus>(`/api/system/addons/${encodeURIComponent(key)}/stop`, { method: "POST" }),
  updateStatus: () => request<components["schemas"]["UpdateStatus"]>("/api/system/update"),
  pickUpdateFile: () =>
    request<components["schemas"]["ChosenPackage"]>("/api/system/update/pick", { method: "POST" }),
  checkUpdate: (body: components["schemas"]["UpdateRequest"]) =>
    request<components["schemas"]["PackageAbout"]>("/api/system/update/check", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  startUpdate: (body: components["schemas"]["UpdateRequest"]) =>
    request<components["schemas"]["UpdateStarted"]>("/api/system/update", {
      method: "POST",
      headers: { "X-Solid-Confirm": "update" },
      body: JSON.stringify(body),
    }),
  stopApp: () =>
    request<{ status: string }>("/api/system/stop", {
      method: "POST",
      headers: { "X-Solid-Confirm": "stop" },
    }),
  cloudStatus: (remote: string) =>
    request<CloudStatus>(`/api/cloud/status?remote_name=${encodeURIComponent(remote)}`),
  cloudRecords: (remote: string, state: CloudSyncState | null) =>
    request<CloudRecord[]>(
      `/api/cloud/reconciliation?remote_name=${encodeURIComponent(remote)}${state ? `&state=${state}` : ""}`
    ),
  indexCloud: (remote_name: string, folder_path: string) =>
    request<components["schemas"]["IndexResult"]>("/api/cloud/index", {
      method: "POST",
      body: JSON.stringify({ provider: "RCLONE_REMOTE", remote_name, folder_path }),
    }),
  reconcileCloud: (remote_name: string, folder_path: string) =>
    request<components["schemas"]["ReconcileResult"]>("/api/cloud/reconcile", {
      method: "POST",
      body: JSON.stringify({ remote_name, folder_path, include_local_only_roots: false }),
    }),
  uploadCloud: (recordId: string) =>
    request<components["schemas"]["UploadResult"]>(`/api/cloud/upload/${encodeURIComponent(recordId)}`, {
      method: "POST",
    }),
  readAgainForUpload: (recordId: string) =>
    request<components["schemas"]["ReadAgainResult"]>(
      `/api/cloud/read-again/${encodeURIComponent(recordId)}`,
      { method: "POST" }
    ),
  offloadCloud: (recordId: string) =>
    request<components["schemas"]["OffloadResult"]>(`/api/cloud/offload/${encodeURIComponent(recordId)}`, {
      method: "POST",
    }),
  summary: () => request<DashboardSummary>("/api/dashboard/summary"),
  gpuStatus: () => request<GpuStatus>("/api/gpu/status"),
  usageToday: () => request<DailyUsage>("/api/usage/today"),

  listRoots: () => request<WatchedRoot[]>("/api/roots"),
  createRoot: (body: {
    name: string;
    root_path: string;
    local_only: boolean;
    is_intake?: boolean;
    confirm_synced?: boolean;
    is_project_container: boolean;
    use_polling?: boolean;
    poll_interval_seconds?: number;
    processing_level?: ProcessingLevel;
    folder_levels?: Record<string, SubfolderLevel>;
  }) => request<WatchedRoot>("/api/roots", { method: "POST", body: JSON.stringify(body) }),
  updateRoot: (
    id: string,
    body: {
      enabled?: boolean;
      local_only?: boolean;
      is_project_container?: boolean;
      use_polling?: boolean;
      poll_interval_seconds?: number;
      processing_level?: ProcessingLevel;
      folder_levels?: Record<string, SubfolderLevel>;
      ignore_globs?: string[];
    }
  ) => request<WatchedRoot>(`/api/roots/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteRoot: (id: string) => request<void>(`/api/roots/${encodeURIComponent(id)}`, { method: "DELETE" }),
  reconcileRoot: (id: string, background = false) =>
    request<components["schemas"]["RootScan"]>(`/api/roots/${id}/reconcile${background ? "?background=true" : ""}`, {
      method: "POST",
    }),

  workload: () => request<WorkloadStatus>("/api/workload"),
  updateWorkload: (body: { schedule?: WorkloadStatus["schedule"]; approval_mode?: WorkloadStatus["approval_mode"] }) =>
    request<WorkloadStatus>("/api/workload", { method: "PATCH", body: JSON.stringify(body) }),
  runWorkloadNow: () => request<WorkloadStatus>("/api/workload/run-now", { method: "POST" }),

  listProjects: () => request<Project[]>("/api/projects"),
  createProject: (body: { name: string; description?: string; canonical_folder?: string; keywords: string[] }) =>
    request<Project>("/api/projects", { method: "POST", body: JSON.stringify(body) }),
  setProjectNaming: (id: string, body: ProjectNamingBody) =>
    request<Project>(`/api/projects/${encodeURIComponent(id)}/naming`, { method: "PUT", body: JSON.stringify(body) }),
  namingExample: (body: ProjectNamingBody & { project_name: string }) =>
    request<components["schemas"]["NamingExample"]>("/api/projects/naming-example", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listCategories: () => request<Category[]>("/api/categories"),

  listAssets: (params?: { status?: string; q?: string }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.q) qs.set("q", params.q);
    return request<Asset[]>(`/api/assets?${qs.toString()}`);
  },
  allowCloudForFile: (id: string) => request<void>(`/api/assets/${id}/allow-cloud`, { method: "POST" }),
  keepFilePrivate: (id: string) => request<void>(`/api/assets/${id}/keep-private`, { method: "POST" }),
  indexAsset: (id: string) => request<components["schemas"]["AssetIndexResult"]>(`/api/assets/${id}/index`, { method: "POST" }),
  classifyAsset: (id: string) => request<components["schemas"]["ClassifyResult"]>(`/api/assets/${id}/classify`, { method: "POST" }),
  unlinkAsset: (id: string, link: AssetLink) =>
    request<components["schemas"]["UnlinkResult"]>(`/api/assets/${id}/link/${link.target_type}/${link.target_id}`, {
      method: "DELETE",
    }),
  linkAsset: (id: string, target_type: "PROJECT" | "CATEGORY", target_id: string) =>
    request<components["schemas"]["LinkResult"]>(`/api/assets/${id}/link`, { method: "POST", body: JSON.stringify({ target_type, target_id }) }),
  listSavedSearches: () => request<SavedSearch[]>("/api/searches"),
  saveSearch: (name: string, query: string, filters: SearchFilters) =>
    request<SavedSearch>("/api/searches", { method: "POST", body: JSON.stringify({ name, query, filters }) }),
  runSavedSearch: (id: string) => request<SearchHit[]>(`/api/searches/${id}/run`, { method: "POST" }),
  deleteSavedSearch: (id: string) =>
    request<{ removed: boolean }>(`/api/searches/${id}`, { method: "DELETE" }),

  hybridSearch: (query: string, filters: SearchFilters = {}) =>
    request<SearchHit[]>(
      "/api/search",
      { method: "POST", body: JSON.stringify({ query, use_semantic: true, limit: 25, filters }) }
    ),

  showInFolder: (assetId: string) =>
    request<{ shown: boolean }>(`/api/assets/${assetId}/show-in-folder`, { method: "POST" }),

  projectTimeline: (projectId: string) =>
    request<ProjectTimeline>(`/api/projects/${encodeURIComponent(projectId)}/timeline?days=30`),
  weeklyDigest: (withAi: boolean) =>
    request<WeeklyDigest>(`/api/digest/weekly?days=7&use_ai_summary=${withAi}`),
  listExpiries: (withinDays = 90) => request<RenewalItem[]>(`/api/expiries?within_days=${withinDays}`),
  setExpiryStatus: (id: string, status: "RENEWED" | "DISMISSED") =>
    request<components["schemas"]["ExpiryStatusChanged"]>(`/api/expiries/${encodeURIComponent(id)}/status`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  correctExpiry: (id: string, body: ExpiryCorrection) =>
    request<components["schemas"]["ExpiryCorrected"]>(
      `/api/expiries/${encodeURIComponent(id)}`,
      { method: "PATCH", body: JSON.stringify(body) }
    ),
  listDuplicates: () => request<DuplicateGroup[]>("/api/duplicates"),
  diffDuplicate: (groupId: string) =>
    request<components["schemas"]["GroupComparison"]>(`/api/duplicates/${groupId}/diff`, { method: "POST" }),
  resolveDuplicate: (groupId: string, canonical_asset_id: string, shown_asset_ids: string[]) =>
    request<components["schemas"]["ResolvedGroup"]>(`/api/duplicates/${groupId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ canonical_asset_id, shown_asset_ids }),
    }),
  ignoreDuplicate: (groupId: string) =>
    request<components["schemas"]["IgnoredGroup"]>(`/api/duplicates/${encodeURIComponent(groupId)}/ignore`, {
      method: "POST",
    }),
  diffAssets: (leftId: string, rightId: string) =>
    request<DiffPayload>(`/api/assets/diff?left_id=${encodeURIComponent(leftId)}&right_id=${encodeURIComponent(rightId)}`),

  listProposals: () => request<ActionProposal[]>("/api/proposals?status=PROPOSED"),
  listStaleProposals: () =>
    Promise.all([
      request<ActionProposal[]>("/api/proposals?status=OUT_OF_DATE"),
      request<ActionProposal[]>("/api/proposals?status=EXPIRED"),
      request<ActionProposal[]>("/api/proposals?status=FAILED"),
    ]).then((lists) => lists.flat()),
  sortAgain: (id: string) =>
    request<components["schemas"]["SortAgainQueued"]>(`/api/proposals/${encodeURIComponent(id)}/sort-again`, {
      method: "POST",
    }),
  decideProposal: (
    id: string,
    approved: boolean,
    override_destination?: string,
    keep_folder_local?: boolean
  ) =>
    request<ProposalDecisionResult>(`/api/proposals/${encodeURIComponent(id)}/decide`, {
      method: "POST",
      body: JSON.stringify({
        approved,
        ...(override_destination ? { override_destination } : {}),
        ...(keep_folder_local ? { keep_folder_local } : {}),
      }),
    }),

  decideProposalsBatch: (ids: string[], approved: boolean) =>
    request<BatchDecisionResult>("/api/proposals/decide-batch", {
      method: "POST",
      body: JSON.stringify({ proposal_ids: ids, approved }),
    }),

  createMoveSet: () => request<MoveSet>("/api/move-sets", { method: "POST" }),
  latestMoveSet: () => request<MoveSet | null>("/api/move-sets/latest"),
  getMoveSet: (id: string) => request<MoveSet>(`/api/move-sets/${id}`),
  decideMoveSet: (id: string, fingerprint: string, lineIds: string[]) =>
    request<MoveSet>(`/api/move-sets/${id}/decide`, {
      method: "POST",
      body: JSON.stringify({ fingerprint, line_ids: lineIds }),
    }),
  undoMoveSet: (id: string) => request<MoveSet>(`/api/move-sets/${id}/undo`, { method: "POST" }),
  listAudit: () => request<AuditLogEntry[]>("/api/audit?limit=50"),
  /** `acceptSha256`: changed files the owner agrees to move back, by the hash a refusal named. */
  rollbackAudit: (id: string, acceptSha256: string[] = [], acceptPath?: string) =>
    request<AuditLogEntry>(`/api/audit/${id}/rollback`, {
      method: "POST",
      ...(acceptSha256.length || acceptPath
        ? {
            body: JSON.stringify({
              ...(acceptSha256.length ? { accept_sha256: acceptSha256 } : {}),
              ...(acceptPath ? { accept_path: acceptPath } : {}),
            }),
          }
        : {}),
    }),
  askProjects: (body: {
    question: string;
    scope_type?: "PROJECT" | "CATEGORY" | null;
    scope_id?: string | null;
    provider?: "auto" | "local";
    top_k?: number;
    conversation_id?: string;
  }) => request<RagAnswer>("/api/chat/ask", { method: "POST", body: JSON.stringify(body) }),

  listConversations: () => request<Conversation[]>("/api/chat/conversations"),
  newConversation: (scope: { scope_type?: "PROJECT" | "CATEGORY"; scope_id?: string }) =>
    request<Conversation>("/api/chat/conversations", { method: "POST", body: JSON.stringify(scope) }),
  getConversation: (id: string) =>
    request<Conversation & { turns: ConversationTurn[] }>(`/api/chat/conversations/${id}`),
  renameConversation: (id: string, title: string) =>
    request<Conversation>(`/api/chat/conversations/${id}`, { method: "PATCH", body: JSON.stringify({ title }) }),
  deleteConversation: (id: string) =>
    request<{ removed: boolean }>(`/api/chat/conversations/${id}`, { method: "DELETE" }),

  listIncidents: (unresolved = true) =>
    request<SystemIncident[]>(`/api/incidents?unresolved=${unresolved ? "true" : "false"}`),
  resolveIncident: (id: string) =>
    request<SystemIncident>(`/api/incidents/${encodeURIComponent(id)}/resolve`, { method: "POST" }),
  retryIncident: (id: string) =>
    request<components["schemas"]["IncidentRetry"]>(
      `/api/incidents/${encodeURIComponent(id)}/retry`,
      { method: "POST" }
    ),

  exportRules: () => request<components["schemas"]["RulesExport"]>("/api/rules/export"),
  previewSettingsFile: (content: string) =>
    request<components["schemas"]["SettingsPreview"]>("/api/settings-file/preview", {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  takeFromSettingsFile: (content: string, token: string, take: string[]) =>
    request<components["schemas"]["SettingsTaken"]>("/api/settings-file/take", {
      method: "POST",
      body: JSON.stringify({ content, token, take }),
    }),
  searchFileMap: (q: string) =>
    request<components["schemas"]["MapHits"]>(`/api/file-map/search?q=${encodeURIComponent(q)}`),
  exportFileMap: (folder: string, private_folder_ids: string[], private_files: boolean) =>
    request<components["schemas"]["MapWritten"]>("/api/file-map/export", {
      method: "POST",
      body: JSON.stringify({ folder, private_folder_ids, private_files }),
    }),
  importedMaps: () => request<components["schemas"]["ImportedMaps"]>("/api/file-map/maps"),
  /** Answers with a question instead of reading where it needs a yes first. */
  readMap: async (file: File, replace: boolean, ownPc: boolean): Promise<components["schemas"]["MapUpload"]> => {
    const form = new FormData();
    form.append("file", file);
    form.append("replace", String(replace));
    form.append("own_pc", String(ownPc));
    const res = await fetch("/api/file-map/maps", { method: "POST", body: form });
    if (!res.ok) throw new ApiError(res.status, await res.text(), "The map could not be read");
    return res.json();
  },
  forgetMap: (id: string) => request<void>(`/api/file-map/maps/${encodeURIComponent(id)}`, { method: "DELETE" }),
  diagnostics: () => request<{ text: string }>("/api/diagnostics"),
  writeSettingsFile: (folder: string) =>
    request<components["schemas"]["SettingsFileWritten"]>("/api/settings-file", {
      method: "POST",
      body: JSON.stringify({ folder }),
    }),
  /** Without `add`, only says what the file would add. */
  importRules: (content: string, add: boolean) =>
    request<RulesImportReport>("/api/rules/import", { method: "POST", body: JSON.stringify({ content, add }) }),
  listRules: () => request<SmartRule[]>("/api/rules"),
  createRule: (body: components["schemas"]["SmartRuleCreate"]) =>
    request<SmartRule>("/api/rules", { method: "POST", body: JSON.stringify(body) }),
  toggleRule: (id: string) =>
    request<SmartRule>(`/api/rules/${encodeURIComponent(id)}/toggle`, { method: "PATCH" }),
  deleteRule: (id: string) =>
    request<void>(`/api/rules/${encodeURIComponent(id)}`, { method: "DELETE" }),
  simulateRules: (body: {
    root_id?: string | null;
    rule_id?: string | null;
    limit?: number;
    conflict_policy?: MoveConflictPolicy;
  }) => request<RuleSimulationReport>("/api/rules/simulate", { method: "POST", body: JSON.stringify(body) }),
  /** `readableCopies` also looks at the disk for readable copies; only the Vault screen asks. */
  vaultStatus: (readableCopies = false) =>
    request<VaultStatus>(`/api/vault/status${readableCopies ? "?readable_copies=true" : ""}`),
  vaultUnlock: (passphrase: string, ttl_seconds: number) =>
    request<components["schemas"]["VaultUnlockResult"]>("/api/vault/unlock", {
      method: "POST",
      body: JSON.stringify({ passphrase, ttl_seconds }),
    }),
  vaultLock: () => request<components["schemas"]["VaultLocked"]>("/api/vault/lock", { method: "POST" }),
  vaultItems: () => request<VaultItem[]>("/api/vault/items"),
  vaultCandidates: () => request<VaultCandidate[]>("/api/vault/candidates"),
  vaultReadableCopies: () => request<VaultReadableCopies>("/api/vault/readable-originals"),
  vaultRemoveReadable: (id: string) =>
    request<components["schemas"]["RemovedCopy"]>(
      `/api/vault/readable-originals/${encodeURIComponent(id)}/remove`,
      { method: "POST" }
    ),
  vaultBackupCopies: () => request<components["schemas"]["BackupCopies"]>("/api/vault/backup-copies"),
  vaultRemoveBackupCopies: (copies: { vault_item_id: string; at: string; sha256: string }[]) =>
    request<components["schemas"]["RemovedCopies"]>("/api/vault/backup-copies/remove", {
      method: "POST",
      body: JSON.stringify({ copies }),
    }),
  vaultSeal: (asset_id: string, passphrase_again?: string) =>
    request<components["schemas"]["SealResult"]>("/api/vault/seal", {
      method: "POST",
      body: JSON.stringify({ passphrase_again, asset_id, backend: "AES_256_GCM", quarantine_original: true }),
    }),
  vaultUnseal: (id: string) =>
    request<components["schemas"]["UnsealResult"]>(`/api/vault/unseal/${encodeURIComponent(id)}`, {
      method: "POST",
      body: JSON.stringify({ overwrite: false }),
    }),
  vaultVerify: (id: string) =>
    request<components["schemas"]["VerifyResult"]>(`/api/vault/verify/${encodeURIComponent(id)}`),
  cliAuditStatus: () => request<components["schemas"]["CliTools"]>("/api/audits/cli/status"),
  runCliAudit: (mode: "similar_videos" | "broken_files" | "bad_extensions") =>
    request<CliAuditResult>("/api/audits/cli/run", {
      method: "POST",
      body: JSON.stringify({ mode }),
    }),

  runtimeSettings: () => request<RuntimeSettings>("/api/settings/runtime"),
  updateRuntimeSettings: (values: Partial<Record<RuntimeSettingKey, number | boolean | null>>) =>
    request<RuntimeSettings>("/api/settings/runtime", { method: "PATCH", body: JSON.stringify({ values }) }),
  apiKeys: () => request<ApiKeysStatus>("/api/settings/api-keys"),
  updateApiKeys: (patch: Partial<Record<ApiProviderId, string | null>>) =>
    request<ApiKeysStatus>("/api/settings/api-keys", {
      method: "PATCH",
      headers: { "X-Solid-Confirm": "save" },
      body: JSON.stringify(patch),
    }),
  testApiKey: (provider: ApiProviderId, api_key?: string) =>
    request<ApiKeyTestResult>("/api/settings/api-keys/test", {
      method: "POST",
      body: JSON.stringify(api_key ? { provider, api_key } : { provider }),
    }),

  storageAnalytics: () => request<StorageAnalytics>("/api/analytics/storage"),
  quarantineQueue: () => request<QuarantineQueue>("/api/quarantine/queue?retention_days=30"),
  purgePreview: (asset_ids: string[]) =>
    request<PurgePreview>("/api/quarantine/purge-preview", { method: "POST", body: JSON.stringify({ asset_ids }) }),
  /** Deletes for good. `acknowledged_ids`: the files whose only-copy warning was on the screen. */
  purgeQuarantined: (
    asset_ids: string[],
    acknowledged_ids: string[],
    confirm_phrase: string,
    seen: Record<string, string>,
  ) =>
    request<PurgeResult>("/api/quarantine/purge", {
      method: "POST",
      body: JSON.stringify({ asset_ids, confirm_phrase, acknowledged_ids, seen }),
    }),

  listDrives: (refresh = false) =>
    refresh
      ? request<StorageVolume[]>("/api/drives/refresh", { method: "POST" })
      : request<StorageVolume[]>("/api/drives"),
  driveDetail: (id: string) => request<StorageVolumeDetail>(`/api/drives/${encodeURIComponent(id)}`),
  verifyDrive: (id: string) =>
    request<components["schemas"]["QueuedCheck"]>(`/api/drives/${encodeURIComponent(id)}/verify`, { method: "POST" }),
  ejectDrive: (id: string) =>
    request<components["schemas"]["EjectResult"]>(
      `/api/drives/${encodeURIComponent(id)}/eject`,
      { method: "POST" }
    ),
  reconnectDrive: (id: string) =>
    request<components["schemas"]["ReconnectResult"]>(
      `/api/drives/${encodeURIComponent(id)}/reconnect`,
      { method: "POST" }
    ),

  gpuJobs: () => request<GpuJobsReport>("/api/gpu/jobs"),
  setGpuQueuePaused: (paused: boolean) =>
    request<components["schemas"]["QueueState"]>("/api/gpu/queue", { method: "POST", body: JSON.stringify({ paused }) }),
  vlmStatus: () => request<VlmStatus>("/api/gpu/vlm"),
  loadVlm: () => request<VlmStatus>("/api/gpu/vlm/load", { method: "POST" }),
  evictVlm: () => request<VlmStatus>("/api/gpu/vlm/evict", { method: "POST" }),
  usageBreakdown: () => request<UsageBreakdown>("/api/usage/breakdown"),

  backupFolders: () => request<components["schemas"]["FolderPlaces"][]>("/api/backup/folders"),
  backupHealth: () => request<components["schemas"]["Health"]>("/api/backup/health"),
  backupRunning: () => request<components["schemas"]["Running"]>("/api/backup/running"),
  backupStatus: () => request<BackupStatus>("/api/backup/status"),
  setBackupTarget: (path: string) =>
    request<components["schemas"]["Place"]>("/api/backup/target", { method: "PATCH", body: JSON.stringify({ path }) }),
  backupSuggestions: () => request<BackupPlaceSuggestions>("/api/backup/target/suggestions"),
  setBackupSettings: (keep_db_copies: number) =>
    request<components["schemas"]["KeptCopies"]>("/api/backup/settings", {
      method: "PATCH",
      body: JSON.stringify({ keep_db_copies }),
    }),
  setupRestic: () =>
    request<components["schemas"]["ResticSetup"]>("/api/backup/restic/setup", {
      method: "POST",
      headers: { "X-Solid-Confirm": "setup" },
    }),
  backupSchedules: () => request<BackupSchedule[]>("/api/backup/schedules"),
  updateBackupSchedule: (
    id: string,
    body: Partial<Pick<BackupSchedule, "enabled" | "cadence" | "hour" | "minute" | "weekday">>
  ) =>
    request<BackupSchedule>(`/api/backup/schedules/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  runBackupSchedule: (id: string) =>
    request<components["schemas"]["RunResult"]>(`/api/backup/schedules/${encodeURIComponent(id)}/run`, { method: "POST" }),
  backupSnapshots: () => request<BackupSnapshot[]>("/api/backup/snapshots"),
  restoreDrill: () => request<DrillStatus>("/api/backup/drill"),
  setRestoreDrill: (enabled: boolean) =>
    request<DrillStatus>("/api/backup/drill", { method: "PATCH", body: JSON.stringify({ enabled }) }),
  runRestoreDrill: () =>
    request<components["schemas"]["DrillRun"]>("/api/backup/drill/run", { method: "POST" }),
  restoreTest: (id: string) =>
    request<RestoreTestReport>(`/api/backup/snapshots/${encodeURIComponent(id)}/restore-test`, { method: "POST" }),

  ingestionByDay: (days = 7) => request<IngestionDay[]>(`/api/analytics/ingestion?days=${days}`),
  watcherStatus: () => request<WatcherStatus>("/api/watcher/status"),
  setWatchersPaused: (paused: boolean) =>
    request<WatcherStatus>("/api/watcher/pause-all", { method: "POST", body: JSON.stringify({ paused }) }),
  auditLog: (limit = 200) => request<AuditLogEntry[]>(`/api/audit?limit=${limit}`),
  dropFile: async (rootId: string, file: File): Promise<DropResult> => {
    const form = new FormData();
    form.append("file", file);
    // No JSON Content-Type here: the browser sets the multipart boundary itself.
    const res = await fetch(`/api/roots/${encodeURIComponent(rootId)}/drop`, { method: "POST", body: form });
    if (!res.ok) throw new ApiError(res.status, await res.text(), `Upload failed (${res.status})`);
    return res.json();
  },
};