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

export interface VaultStatusSummary {
  unlocked: boolean;
  seconds_remaining: number;
  sealed_count: number;
}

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

export interface GpuStatus {
  enabled: boolean;
  cuda_available: boolean;
  device_name: string;
  vram_used_mb: number;
  vram_total_mb: number;
  loaded_models: string[];
}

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

export interface WorkloadStatus {
  paused: boolean;
  schedule: "anytime" | "idle" | "night";
  approval_mode: "manual" | "auto";
  run_now_until: string | null;
  state: "paused" | "up_to_date" | "waiting" | "working";
  reason: string | null;
  waiting_to_read: number;
  listed_only: number;
  read: number;
  checked_at: string | null;
}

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

export interface Project {
  id: string;
  name: string;
  slug: string;
  status: string;
  description: string | null;
  canonical_folder: string | null;
  keywords: string[];
}

export interface Category {
  id: string;
  name: string;
  description: string | null;
  is_sensitive: boolean;
}

export interface Asset {
  id: string;
  root_id: string;
  full_path: string;
  filename: string;
  ext: string;
  size_bytes: number;
  sha256: string | null;
  summary: string | null;
  tags: string[];
  status: string;
  work_level?: string | null;
  text_source?: string | null;
  missing_since: string | null;
  last_seen_at: string;
}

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

export interface RagCitation {
  index: number;
  asset_id: string;
  filename: string;
  full_path: string;
  snippet: string;
  page_number?: number | null;
  heading?: string | null;
  chunk_index?: number | null;
}

export type CliAuditResult = components["schemas"]["CliAuditReport"];

export interface RagAnswer {
  answer: string;
  model_used: string;
  method: "local_ai" | "claude" | "deepseek" | "passages";
  note: string | null;
  is_private_local: boolean;
  citations: RagCitation[];
}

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

export interface QueuedJobInfo {
  job_id: string;
  function: string;
  args: string[];
  enqueued_at: string | null;
  success?: boolean;
  status?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number;
}

export interface GpuJobsReport {
  available: boolean;
  error?: string;
  paused?: boolean;
  queued: QueuedJobInfo[];
  running: QueuedJobInfo[];
  recent: QueuedJobInfo[];
}

export interface VlmStatus {
  reachable: boolean;
  model: string;
  loaded: boolean;
  disabled?: boolean;
  size_vram_bytes?: number;
  expires_at?: string | null;
  error?: string;
}

export interface RuntimeSetting {
  value: number | boolean;
  default: number | boolean;
  overridden: boolean;
  min: number | null;
  max: number | null;
  description: string;
}

export type RuntimeSettingKey =
  | "daily_api_spend_cap_usd"
  | "gpu_idle_unload_seconds"
  | "enable_local_gpu"
  | "private_categories_stay_local";
export type RuntimeSettings = Record<RuntimeSettingKey, RuntimeSetting>;

export interface UsageBreakdown {
  today_spend_usd: number;
  daily_cap_usd: number;
  providers: Array<{ provider: string; calls: number; cost_usd: number }>;
  smart_rule_hits_total: number;
}

export interface BackupSchedule {
  id: string;
  name: string;
  kind: "FULL_BACKUP" | "RESTIC_SNAPSHOT" | "RESTIC_CHECK";
  cadence: "HOURLY" | "DAILY" | "WEEKLY";
  hour: number;
  minute: number;
  weekday: number;
  enabled: boolean;
  last_run_at: string | null;
  last_status: string | null;
  next_run_at: string | null;
}

export interface RestoreTestReport {
  passed: boolean;
  checks: Array<{ check: string; ok: boolean; detail: string }>;
  tested_at: string;
}

export interface BackupSnapshot {
  id: string;
  action_type: string;
  created_at: string;
  destination: string | null;
  sha256: string | null;
  size_bytes: number | null;
  status: string;
  snapshot_id: string | null;
  projects: string[];
  restore_test: RestoreTestReport | null;
}

export interface BackupMethod {
  method: "restic" | "robocopy" | "rsync" | "rclone_copy" | "off";
  label: string;
  keeps_versions: boolean;
  encrypted: boolean;
  reason: string | null;
}

export interface BackupSizes {
  database: { count: number | null; bytes: number | null; on_this_computer?: boolean };
  files: { bytes: number | null; reason: string | null };
  plain_dumps_in_cloud?: number | null;
}

export interface BackupPlaceSuggestions {
  drives: { path: string; label: string; removable: boolean; free_bytes: number; total_bytes: number }[];
  cloud_folders: { name: string; path: string }[];
}

export interface BackupStatus {
  configured_target: string | null;
  restic_repository_configured: boolean;
  available_tools: Record<string, boolean>;
  method?: BackupMethod;
  restic_set_up?: boolean;
  cloud_target?: boolean;
  cloud_warning?: string | null;
  plain_copies_in_cloud?: string[];
  keep_db_copies?: number;
  sizes?: BackupSizes;
}

export interface IngestionDay {
  date: string;
  files: number;
  bytes: number;
}

export interface WatcherStatus {
  paused: boolean;
  paused_root_ids: string[];
  enabled_roots: number;
}

export type ApiProviderId = "anthropic" | "deepseek";

export interface ApiKeyProviderStatus {
  configured: boolean;
  source: "secret_store" | "env" | "none";
  masked: string | null;
  model: string;
}

export type ApiKeysStatus = Record<ApiProviderId, ApiKeyProviderStatus>;

export interface ApiKeyTestResult {
  ok: boolean;
  provider: ApiProviderId;
  status_code: number | null;
  configured_model: string;
  model_available: boolean | null;
  available_models: string[];
  message: string;
}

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
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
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
  indexAsset: (id: string) => request<Record<string, unknown>>(`/api/assets/${id}/index`, { method: "POST" }),
  classifyAsset: (id: string) => request<Record<string, unknown>>(`/api/assets/${id}/classify`, { method: "POST" }),
  linkAsset: (id: string, target_type: "PROJECT" | "CATEGORY", target_id: string) =>
    request(`/api/assets/${id}/link`, { method: "POST", body: JSON.stringify({ target_type, target_id }) }),
  hybridSearch: (query: string) =>
    request<Array<{ asset_id: string; filename: string; full_path: string; status: string; score: number; preview: string | null }>>(
      "/api/search",
      { method: "POST", body: JSON.stringify({ query, use_semantic: true, limit: 25 }) }
    ),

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
  vaultStatus: () => request<VaultStatusSummary>("/api/vault/status"),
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
    request<{ paused: boolean }>("/api/gpu/queue", { method: "POST", body: JSON.stringify({ paused }) }),
  vlmStatus: () => request<VlmStatus>("/api/gpu/vlm"),
  loadVlm: () => request<VlmStatus>("/api/gpu/vlm/load", { method: "POST" }),
  evictVlm: () => request<VlmStatus>("/api/gpu/vlm/evict", { method: "POST" }),
  usageBreakdown: () => request<UsageBreakdown>("/api/usage/breakdown"),

  backupStatus: () => request<BackupStatus>("/api/backup/status"),
  setBackupTarget: (path: string) =>
    request<BackupStatus>("/api/backup/target", { method: "PATCH", body: JSON.stringify({ path }) }),
  backupSuggestions: () => request<BackupPlaceSuggestions>("/api/backup/target/suggestions"),
  setBackupSettings: (keep_db_copies: number) =>
    request<{ keep_db_copies: number }>("/api/backup/settings", {
      method: "PATCH",
      body: JSON.stringify({ keep_db_copies }),
    }),
  setupRestic: () =>
    request<{ repository: string; recovery_key: string; message: string }>("/api/backup/restic/setup", {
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
    request<Record<string, unknown>>(`/api/backup/schedules/${encodeURIComponent(id)}/run`, { method: "POST" }),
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