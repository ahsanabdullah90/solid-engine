import React, { useEffect, useState } from "react";
import { Columns2, Copy, FileWarning, Sparkles, Trash2, XCircle } from "lucide-react";
import { api, CliAuditResult, DuplicateGroup, errorMessage, formatBytes } from "../api/client";
import SideBySideDiffModal from "../components/SideBySideDiffModal";

const IMAGE_EXTS = new Set([".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tiff", ".tif"]);

function isImageFilename(filename: string): boolean {
  const dot = filename.lastIndexOf(".");
  return dot >= 0 && IMAGE_EXTS.has(filename.slice(dot).toLowerCase());
}

const METHOD_TEXT: Record<string, string> = {
  claude: "Compared by Claude Haiku",
  local_ai: "Compared by local AI",
  plain: "Plain comparison, no AI",
};

export default function DuplicatesPage() {
  const [groups, setGroups] = useState<DuplicateGroup[]>([]);
  const [selectedCanonical, setSelectedCanonical] = useState<Record<string, string>>({});
  const [inspectGroup, setInspectGroup] = useState<DuplicateGroup | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [czkawkaAvailable, setCzkawkaAvailable] = useState<boolean | null>(null);
  const [cliBusy, setCliBusy] = useState(false);
  const [cliResult, setCliResult] = useState<CliAuditResult | null>(null);
  const [aiCompare, setAiCompare] = useState(false);
  const [methodById, setMethodById] = useState<Record<string, string>>({});

  const load = async () => {
    const [data, cliStatus] = await Promise.all([
      api.listDuplicates(),
      api.cliAuditStatus().catch(() => ({ czkawka_cli: false })),
    ]);
    setGroups(data);
    setCzkawkaAvailable(cliStatus.czkawka_cli);
    const defaults: Record<string, string> = {};
    for (const g of data) {
      if (g.canonical_asset_id) defaults[g.id] = g.canonical_asset_id;
    }
    setSelectedCanonical(defaults);
  };

  useEffect(() => {
    load().catch((e) => setNotice(String(e)));
    // The system report says whether any AI can compare files; without one the summary is plain.
    api
      .systemCheck()
      .then((report) => {
        const dup = report.modules.find((m) => m.key === "duplicates");
        setAiCompare(!!dup && !dup.now.includes("plain summary (no AI)"));
      })
      .catch(() => setAiCompare(false));
  }, []);

  const handleClaudeDiff = async (groupId: string) => {
    setBusyId(groupId);
    try {
      const res = await api.diffDuplicate(groupId);
      const used = res.method === "saved" ? res.original_method : res.method;
      if (used) setMethodById((prev) => ({ ...prev, [groupId]: used }));
      setNotice("Summary updated.");
      await load();
    } catch (e) {
      setNotice(String(e));
    } finally {
      setBusyId(null);
    }
  };

  const handleResolve = async (groupId: string) => {
    const keepId = selectedCanonical[groupId];
    if (!keepId) return;
    setBusyId(groupId);
    try {
      await api.resolveDuplicate(groupId, keepId);
      setNotice("Duplicates safely moved to .solid_quarantine (reversible from Audit Log).");
      await load();
    } catch (e) {
      setNotice(errorMessage(e));
    } finally {
      setBusyId(null);
    }
  };

  const handleIgnore = async (groupId: string) => {
    setBusyId(groupId);
    try {
      await api.ignoreDuplicate(groupId);
      setNotice("Duplicate group marked as ignored (no files moved).");
      await load();
    } catch (e) {
      setNotice(String(e));
    } finally {
      setBusyId(null);
    }
  };

  const handleCliAudit = async (mode: "similar_videos" | "broken_files" | "bad_extensions") => {
    setCliBusy(true);
    try {
      const res = await api.runCliAudit(mode);
      setCliResult(res);
    } catch (e) {
      setNotice(String(e));
    } finally {
      setCliBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      {notice && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-sm text-indigo-200">
          {notice}
        </div>
      )}

      {groups.length === 0 && (
        <div className="surface-card rounded-2xl p-8 text-center text-sm text-slate-400">
          No open exact or near-duplicate groups found.
        </div>
      )}

      <div className="space-y-4">
        {groups.map((g) => (
          <div key={g.id} className="surface-card rounded-2xl p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Copy className="h-4 w-4 text-amber-400" />
                <span className="rounded bg-white/[0.06] px-2 py-0.5 font-mono text-xs font-medium text-sky-300">
                  {g.match_type}
                </span>
                <span className="font-mono text-xs text-slate-400 tabular-nums">
                  Similarity {(g.similarity_score * 100).toFixed(1)}% · Reclaimable{" "}
                  {formatBytes(g.reclaimable_bytes)}
                </span>
              </div>
              <div className="flex flex-wrap gap-2">
                {g.members.length >= 2 && (
                  <button
                    type="button"
                    onClick={() => setInspectGroup(g)}
                    className="inline-flex items-center gap-1 rounded-xl border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs text-sky-200 hover:bg-sky-500/20"
                  >
                    <Columns2 className="h-3.5 w-3.5" /> Compare Side-by-Side
                  </button>
                )}
                {g.members.length >= 2 && (
                  <button
                    type="button"
                    disabled={busyId === g.id}
                    onClick={() => handleClaudeDiff(g.id)}
                    className="inline-flex items-center gap-1 rounded-xl border border-violet-500/40 bg-violet-500/10 px-3 py-1.5 text-xs text-violet-200 hover:bg-violet-500/20 disabled:opacity-50"
                  >
                    <Sparkles className="h-3.5 w-3.5" />{" "}
                    {aiCompare ? "Compare with AI" : "Summarise differences"}
                  </button>
                )}
                <button
                  type="button"
                  disabled={busyId === g.id}
                  onClick={() => handleIgnore(g.id)}
                  className="inline-flex items-center gap-1 rounded-xl border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs text-slate-300 hover:bg-white/[0.08] disabled:opacity-50"
                >
                  <XCircle className="h-3.5 w-3.5" /> Ignore Group
                </button>
                <button
                  type="button"
                  disabled={busyId === g.id}
                  onClick={() => handleResolve(g.id)}
                  className="inline-flex items-center gap-1 rounded-xl bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-500 disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5" /> Keep Selected &amp; Quarantine Others
                </button>
              </div>
            </div>

            {g.diff_summary && (
              <div className="mb-3 rounded-xl border border-violet-500/30 bg-violet-500/10 p-3 text-xs text-violet-100">
                <strong>Summary:</strong> {g.diff_summary}
                <div className="mt-1 text-[11px] text-violet-300/80">
                  {METHOD_TEXT[methodById[g.id] ?? g.diff_method ?? ""] ?? "Compared earlier"}.
                  Private files are compared on this computer only.
                </div>
              </div>
            )}

            <div className="space-y-2">
              {g.members.map((m) => (
                <label
                  key={m.asset_id}
                  className={`flex cursor-pointer items-center justify-between rounded-xl border p-3 text-xs transition ${
                    selectedCanonical[g.id] === m.asset_id
                      ? "border-emerald-500/60 bg-emerald-500/10"
                      : "surface-inset hover:border-white/15"
                  }`}
                >
                  <div className="flex items-center gap-3">
                    <input
                      type="radio"
                      name={`group-${g.id}`}
                      checked={selectedCanonical[g.id] === m.asset_id}
                      onChange={() =>
                        setSelectedCanonical((prev) => ({ ...prev, [g.id]: m.asset_id }))
                      }
                    />
                    {(g.match_type === "NEAR_IMAGE" || isImageFilename(m.filename)) && (
                      <img
                        src={`/api/assets/${encodeURIComponent(m.asset_id)}/thumbnail`}
                        alt=""
                        loading="lazy"
                        onError={(e) => {
                          e.currentTarget.style.display = "none";
                        }}
                        className="h-10 w-10 shrink-0 rounded border border-white/10 bg-slate-900 object-cover"
                      />
                    )}
                    <div>
                      <div className="font-medium text-white">{m.filename}</div>
                      <div className="font-mono text-[11px] text-slate-400">{m.full_path}</div>
                    </div>
                  </div>
                  <div className="text-right font-mono text-slate-400 tabular-nums">
                    <div>{formatBytes(m.size_bytes)}</div>
                    <div>Score {m.canonical_score}</div>
                  </div>
                </label>
              ))}
            </div>
          </div>
        ))}
      </div>

      {/* Deep Media & Integrity Audit (optional czkawka_cli) */}
      <div className="surface-card rounded-2xl p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FileWarning className="h-4 w-4 text-sky-400" />
            <h2 className="font-display text-sm font-bold text-white">
              Deep Media &amp; Integrity Audit (czkawka_cli)
            </h2>
            <span
              className={`rounded px-2 py-0.5 font-mono text-[10px] ${
                czkawkaAvailable
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-slate-800 text-slate-400"
              }`}
            >
              {czkawkaAvailable ? "Installed" : "Optional CLI Not Installed"}
            </span>
          </div>
          <div className="flex flex-wrap gap-2 text-xs">
            <button
              type="button"
              disabled={cliBusy}
              onClick={() => handleCliAudit("similar_videos")}
              className="rounded-xl border border-white/10 bg-white/[0.04] px-3 py-1.5 text-slate-200 hover:bg-white/[0.08] disabled:opacity-50"
            >
              Similar Videos
            </button>
            <button
              type="button"
              disabled={cliBusy}
              onClick={() => handleCliAudit("broken_files")}
              className="rounded-xl border border-white/10 bg-white/[0.04] px-3 py-1.5 text-slate-200 hover:bg-white/[0.08] disabled:opacity-50"
            >
              Corrupt Files
            </button>
            <button
              type="button"
              disabled={cliBusy}
              onClick={() => handleCliAudit("bad_extensions")}
              className="rounded-xl border border-white/10 bg-white/[0.04] px-3 py-1.5 text-slate-200 hover:bg-white/[0.08] disabled:opacity-50"
            >
              Mismatched Extensions
            </button>
          </div>
        </div>

        {cliResult && (
          <div className="surface-inset mt-3 rounded-xl p-3 text-xs">
            <div className="font-mono text-[11px] text-sky-300">
              {cliResult.mode}: {cliResult.status} ({cliResult.count} findings)
              {cliResult.reason ? ` — ${cliResult.reason}` : ""}
            </div>
            {cliResult.findings.length > 0 && (
              <pre className="mt-2 max-h-40 overflow-y-auto font-mono text-[11px] text-slate-300 scrollbar-thin">
                {JSON.stringify(cliResult.findings, null, 2)}
              </pre>
            )}
          </div>
        )}
      </div>

      {inspectGroup && inspectGroup.members.length >= 2 && (
        <SideBySideDiffModal
          left={inspectGroup.members[0]}
          right={inspectGroup.members[1]}
          onClose={() => setInspectGroup(null)}
          onKeepCanonical={async (keepId) => {
            await api.resolveDuplicate(inspectGroup.id, keepId);
            setInspectGroup(null);
            setNotice("Duplicates safely moved to .solid_quarantine (reversible from Audit Log).");
            await load();
          }}
        />
      )}
    </div>
  );
}
