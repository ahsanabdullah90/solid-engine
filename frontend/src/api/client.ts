export type AppTab =
  | "dashboard"
  | "hub"
  | "inbox"
  | "duplicates"
  | "cloud"
  | "vault"
  | "quarantine";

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
  last_reconciled_at: string | null;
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
  missing_since: string | null;
  last_seen_at: string;
}

export interface DuplicateMember {
  asset_id: string;
  full_path: string;
  filename: string;
  size_bytes: number;
  canonical_score: number;
}

export interface DuplicateGroup {
  id: string;
  match_type: string;
  similarity_score: number;
  canonical_asset_id: string | null;
  diff_summary: string | null;
  reclaimable_bytes: number;
  members: DuplicateMember[];
}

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

export interface DiffPayload {
  left_label: string;
  right_label: string;
  added_lines: number;
  removed_lines: number;
  lines: string[];
}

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

export interface CliAuditResult {
  status: string;
  available: boolean;
  mode: "similar_videos" | "broken_files" | "bad_extensions";
  count: number;
  findings: Array<Record<string, unknown>>;
  reason?: string;
}

export interface RagAnswer {
  answer: string;
  model_used: string;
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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `Request failed (${res.status})`);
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
  }) => request<WatchedRoot>("/api/roots", { method: "POST", body: JSON.stringify(body) }),
  updateRoot: (
    id: string,
    body: {
      enabled?: boolean;
      local_only?: boolean;
      is_project_container?: boolean;
      use_polling?: boolean;
      poll_interval_seconds?: number;
    }
  ) => request<WatchedRoot>(`/api/roots/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteRoot: (id: string) => request<void>(`/api/roots/${encodeURIComponent(id)}`, { method: "DELETE" }),
  reconcileRoot: (id: string) => request<Record<string, unknown>>(`/api/roots/${id}/reconcile`, { method: "POST" }),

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

  listDuplicates: () => request<DuplicateGroup[]>("/api/duplicates"),
  diffDuplicate: (groupId: string) =>
    request<{ group_id: string; analysis: { diff_summary?: string; recommended_keep?: string; rationale?: string } }>(
      `/api/duplicates/${groupId}/diff`,
      { method: "POST" }
    ),
  resolveDuplicate: (groupId: string, canonical_asset_id: string) =>
    request(`/api/duplicates/${groupId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ canonical_asset_id }),
    }),
  ignoreDuplicate: (groupId: string) =>
    request<{ group_id: string; status: string }>(
      `/api/duplicates/${encodeURIComponent(groupId)}/ignore`,
      { method: "POST" }
    ),
  diffAssets: (leftId: string, rightId: string) =>
    request<DiffPayload>(`/api/assets/diff?left_id=${encodeURIComponent(leftId)}&right_id=${encodeURIComponent(rightId)}`),
  previewAssetText: async (assetId: string): Promise<string> => {
    const res = await fetch(`/api/assets/${encodeURIComponent(assetId)}/preview`);
    if (!res.ok) {
      const text = await res.text();
      throw new Error(text || `Preview failed (${res.status})`);
    }
    return res.text();
  },

  listProposals: () => request<ActionProposal[]>("/api/proposals?status=PROPOSED"),
  decideProposal: (id: string, approved: boolean, override_destination?: string) =>
    request(`/api/proposals/${encodeURIComponent(id)}/decide`, {
      method: "POST",
      body: JSON.stringify(
        override_destination ? { approved, override_destination } : { approved }
      ),
    }),

  listAudit: () => request<AuditLogEntry[]>("/api/audit?limit=50"),
  rollbackAudit: (id: string) => request<AuditLogEntry>(`/api/audit/${id}/rollback`, { method: "POST" }),
  askProjects: (body: {
    question: string;
    scope_type?: "PROJECT" | "CATEGORY" | null;
    scope_id?: string | null;
    provider?: "auto" | "local" | "deepseek" | "claude";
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
  cliAuditStatus: () => request<{ czkawka_cli: boolean }>("/api/audits/cli/status"),
  runCliAudit: (mode: "similar_videos" | "broken_files" | "bad_extensions") =>
    request<CliAuditResult>("/api/audits/cli/run", {
      method: "POST",
      body: JSON.stringify({ mode }),
    }),
};
