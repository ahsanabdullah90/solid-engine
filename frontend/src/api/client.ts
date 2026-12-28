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

export interface SmartRule {
  id: string;
  name: string;
  priority: number;
  enabled: boolean;
  path_prefix: string | null;
  filename_glob: string | null;
  ext: string | null;
  keyword_any: string[];
  target_type: "PROJECT" | "CATEGORY";
  target_id: string;
  auto_move_folder: string | null;
  hit_count: number;
  created_from_feedback: boolean;
  created_at: string;
}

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

export type VaultStatus = components["schemas"]["VaultStatus"];
export type VaultItem = components["schemas"]["VaultItemRow"];
export type VaultCandidate = components["schemas"]["VaultCandidateRow"];
export type VaultReadableCopies = components["schemas"]["ReadableCopies"];

export interface DashboardSummary {
  total_assets: number;
  linked_count: number;
  inbox_count: number;
  missing_count: number;
  quarantined_count: number;
  open_duplicate_groups: number;
  reclaimable_bytes: number;
  pending_proposals: number;
  total_projects: number;
  total_roots: number;
}

export type GpuStatus = components["schemas"]["GpuStatus"];

export interface DailyUsage {
  today_spend_usd: number;
  daily_cap_usd: number;
  remaining_usd: number;
}

export interface WatchedRoot {
  id: string;
  name: string;
  root_path: string;
  local_only: boolean;
  is_project_container: boolean;
  enabled: boolean;
  use_polling?: boolean;
  poll_interval_seconds?: number;
  ignore_globs?: string[];
  processing_level: ProcessingLevel;
  folder_levels: Record<string, SubfolderLevel>;
  system_folder: boolean;
  last_reconciled_at: string | null;
}

export type ProcessingLevel = "list" | "read" | "full";
export type SubfolderLevel = "skip" | ProcessingLevel;

export type WorkloadStatus = components["schemas"]["WorkloadStatus"];

export interface ProposalDecisionResult {
  proposal_id: string;
  /** EXECUTED, REJECTED, OUT_OF_DATE, DESTINATION_REFUSED, NOT_CARRIED_OUT, ... */
  result: string;
}

export interface BatchDecisionResult {
  decided: number;
  proposal_ids: string[];
  skipped: { proposal_id: string; reason: string }[];
}

export type Project = components["schemas"]["ProjectRead"];

export type Category = components["schemas"]["CategoryRead"];

export type Asset = components["schemas"]["AssetRead"];

export interface RenewalItem {
  id: string;
  asset_id: string | null;
  document_type: string;
  title: string;
  expires_on: string;
  days_remaining: number;
  urgency: "EXPIRED" | "CRITICAL" | "URGENT" | "UPCOMING" | "OK";
  snippet: string | null;
  verified_by_user: boolean;
  reminder_days_before: number;
}

export interface ExpiryCorrection {
  expires_on?: string;
  title?: string;
  document_type?: string;
  reminder_days_before?: number;
}
export type DuplicateMember = components["schemas"]["DuplicateMemberRead"];
export type DuplicateGroup = components["schemas"]["DuplicateGroupRead"];

export interface ActionProposal {
  id: string;
  asset_id: string;
  action_type: string;
  payload: Record<string, string>;
  reason: string | null;
  status: string;
  created_at: string;
}

export interface AuditLogEntry {
  id: string;
  action_type: string;
  source_path: string | null;
  dest_path: string | null;
  sha256_before: string | null;
  sha256_after: string | null;
  details?: Record<string, unknown>;
  reversible: boolean;
  reverted_at: string | null;
  created_at: string;
}

export interface ProjectHealthAlert {
  severity: "CRITICAL" | "WARNING" | "INFO";
  code: string;
  target_type: string;
  target_id: string;
  title: string;
  detail: string;
}

export interface ProjectHealthItem {
  project_id: string;
  name: string;
  canonical_folder: string | null;
  backup_status: string;
  is_stale: boolean;
  days_since_activity: number | null;
  linked_assets: number;
  missing_assets: number;
  notes: string[];
}

export interface ProjectHealthReport {
  overall_status: "HEALTHY" | "WARNING" | "CRITICAL";
  generated_at: string;
  alert_counts: { critical: number; warning: number; info: number };
  alerts: ProjectHealthAlert[];
  projects: ProjectHealthItem[];
  missing_files: Array<{ asset_id: string; filename: string; full_path: string; missing_since: string | null }>;
}

export type DiffPayload = components["schemas"]["TextDiff"];

export type RagCitation = components["schemas"]["Citation"];

export type CliAuditResult = components["schemas"]["CliAuditReport"];

export type RagAnswer = components["schemas"]["ChatAnswer"];
export type SearchHit = components["schemas"]["SearchHit"];
export type ProjectTimeline = components["schemas"]["ProjectTimeline"];
export type WeeklyDigest = components["schemas"]["WeeklyDigest"];

export interface SystemIncident {
  id: string;
  service: string;
  severity: "WARNING" | "ERROR" | "CRITICAL";
  error_code: string;
  message: string;
  traceback: string | null;
  context: Record<string, unknown>;
  retry_count: number;
  created_at: string;
  resolved_at: string | null;
}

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

export type BackupSnapshot = components["schemas"]["Snapshot"];

export type BackupMethod = components["schemas"]["Method"];

export type BackupSizes = components["schemas"]["Sizes"];

export type BackupPlaceSuggestions = components["schemas"]["PlaceSuggestions"];

export type BackupStatus = components["schemas"]["BackupStatus"];

export interface IngestionDay {
  date: string;
  files: number;
  bytes: number;
}

export type WatcherStatus = components["schemas"]["WatcherStatus"];

export type ApiProviderId = "anthropic" | "deepseek";

export type ApiKeyProviderStatus = components["schemas"]["ApiKeyProviderStatus"];

export type ApiKeysStatus = components["schemas"]["ApiKeysStatus"];

export type ApiKeyTestResult = components["schemas"]["ApiKeyTestResult"];

export interface DropResult {
  path: string;
  filename: string;
  ingest: { status: string; job_id?: string | null };
}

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
  projectHealth: () => request<ProjectHealthReport>("/api/health/projects"),
  stopStatus: () => request<{ available: boolean }>("/api/system/stop"),
  rootSyncWarnings: () => request<Record<string, string[]>>("/api/roots/sync-warnings"),
  rootRelocations: () =>
    request<Array<{ root_id: string; name: string; old_path: string; candidates: string[] }>>(
      "/api/roots/relocations"
    ),
  relocateRoot: (id: string, new_path: string) =>
    request<{ new_path: string; files_updated: number }>(
      `/api/roots/${encodeURIComponent(id)}/relocate`,
      { method: "POST", body: JSON.stringify({ new_path }) }
    ),
  databasePlace: () =>
    request<{
      data_folder: string;
      inside_app_folder: boolean;
      cloud_synced_by: string[];
      move_command: string;
    }>("/api/system/database-place"),
  systemCheck: (refresh = false) =>
    request<SystemCheckReport>(`/api/system/check${refresh ? "?refresh=true" : ""}`),
  addon: (key: string) => request<AddonStatus>(`/api/system/addons/${encodeURIComponent(key)}`),
  installAddon: (key: string) =>
    request<AddonStatus>(`/api/system/addons/${encodeURIComponent(key)}/install`, {
      method: "POST",
      headers: { "X-Solid-Confirm": "install" },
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
      body: JSON.stringify({ allow_local_only_upload: false }),
    }),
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
    request<Record<string, unknown>>(`/api/roots/${id}/reconcile${background ? "?background=true" : ""}`, {
      method: "POST",
    }),

  workload: () => request<WorkloadStatus>("/api/workload"),
  updateWorkload: (body: { schedule?: WorkloadStatus["schedule"]; approval_mode?: WorkloadStatus["approval_mode"] }) =>
    request<WorkloadStatus>("/api/workload", { method: "PATCH", body: JSON.stringify(body) }),
  runWorkloadNow: () => request<WorkloadStatus>("/api/workload/run-now", { method: "POST" }),

  listProjects: () => request<Project[]>("/api/projects"),
  createProject: (body: { name: string; description?: string; canonical_folder?: string; keywords: string[] }) =>
    request<Project>("/api/projects", { method: "POST", body: JSON.stringify(body) }),
  listCategories: () => request<Category[]>("/api/categories"),

  listAssets: (params?: { status?: string; q?: string }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.q) qs.set("q", params.q);
    return request<Asset[]>(`/api/assets?${qs.toString()}`);
  },
  indexAsset: (id: string) => request<components["schemas"]["AssetIndexResult"]>(`/api/assets/${id}/index`, { method: "POST" }),
  classifyAsset: (id: string) => request<components["schemas"]["ClassifyResult"]>(`/api/assets/${id}/classify`, { method: "POST" }),
  linkAsset: (id: string, target_type: "PROJECT" | "CATEGORY", target_id: string) =>
    request<components["schemas"]["LinkResult"]>(`/api/assets/${id}/link`, { method: "POST", body: JSON.stringify({ target_type, target_id }) }),
  hybridSearch: (query: string) =>
    request<SearchHit[]>(
      "/api/search",
      { method: "POST", body: JSON.stringify({ query, use_semantic: true, limit: 25 }) }
    ),

  projectTimeline: (projectId: string) =>
    request<ProjectTimeline>(`/api/projects/${encodeURIComponent(projectId)}/timeline?days=30`),
  weeklyDigest: (withAi: boolean) =>
    request<WeeklyDigest>(`/api/digest/weekly?days=7&use_ai_summary=${withAi}`),
  listExpiries: (withinDays = 90) => request<RenewalItem[]>(`/api/expiries?within_days=${withinDays}`),
  setExpiryStatus: (id: string, status: "RENEWED" | "DISMISSED") =>
    request<{ id: string; status: string }>(`/api/expiries/${encodeURIComponent(id)}/status`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  correctExpiry: (id: string, body: ExpiryCorrection) =>
    request<{ id: string; expires_on: string; verified_by_user: boolean }>(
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
  previewAssetText: async (assetId: string): Promise<string> => {
    const res = await fetch(`/api/assets/${encodeURIComponent(assetId)}/preview`);
    if (!res.ok) {
      const text = await res.text();
      throw new ApiError(res.status, text, `Preview failed (${res.status})`);
    }
    return res.text();
  },

  listProposals: () => request<ActionProposal[]>("/api/proposals?status=PROPOSED"),
  listStaleProposals: () =>
    Promise.all([
      request<ActionProposal[]>("/api/proposals?status=OUT_OF_DATE"),
      request<ActionProposal[]>("/api/proposals?status=EXPIRED"),
      request<ActionProposal[]>("/api/proposals?status=FAILED"),
    ]).then((lists) => lists.flat()),
  sortAgain: (id: string) =>
    request(`/api/proposals/${encodeURIComponent(id)}/sort-again`, { method: "POST" }),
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

  listAudit: () => request<AuditLogEntry[]>("/api/audit?limit=50"),
  rollbackAudit: (id: string) => request<AuditLogEntry>(`/api/audit/${id}/rollback`, { method: "POST" }),
  askProjects: (body: {
    question: string;
    scope_type?: "PROJECT" | "CATEGORY" | null;
    scope_id?: string | null;
    provider?: "auto" | "local";
    top_k?: number;
  }) => request<RagAnswer>("/api/chat/ask", { method: "POST", body: JSON.stringify(body) }),

  listIncidents: (unresolved = true) =>
    request<SystemIncident[]>(`/api/incidents?unresolved=${unresolved ? "true" : "false"}`),
  resolveIncident: (id: string) =>
    request<SystemIncident>(`/api/incidents/${encodeURIComponent(id)}/resolve`, { method: "POST" }),
  retryIncident: (id: string) =>
    request<{ incident_id: string; status: string; asset_id: string | null; enqueued: boolean }>(
      `/api/incidents/${encodeURIComponent(id)}/retry`,
      { method: "POST" }
    ),

  listRules: () => request<SmartRule[]>("/api/rules"),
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
  purgeQuarantined: (asset_ids: string[], acknowledged_ids: string[], confirm_phrase: string) =>
    request<PurgeResult>("/api/quarantine/purge", {
      method: "POST",
      body: JSON.stringify({ asset_ids, confirm_phrase, acknowledged_ids }),
    }),

  listDrives: (refresh = false) => request<StorageVolume[]>(`/api/drives${refresh ? "?refresh=true" : ""}`),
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