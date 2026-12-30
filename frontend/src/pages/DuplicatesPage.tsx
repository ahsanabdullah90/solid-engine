import React, { useEffect, useMemo, useRef, useState } from "react";
import PathText from "../components/PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Columns2, Copy, FileWarning, Sparkles, Trash2, XCircle } from "lucide-react";
import { api, CliAuditResult, DuplicateGroup, errorMessage, formatBytes } from "../api/client";
import SideBySideDiffModal from "../components/SideBySideDiffModal";
import { filesMoved } from "../api/liveEvents";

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

/** Every query for this screen starts with the "duplicates" group (api/liveEvents.ts). */
const LIST = ["duplicates", "list"] as const;
const UNDO = "Undo it here, or later in Inbox & Smart Rules, Record of file moves.";

export default function DuplicatesPage() {
  const queryClient = useQueryClient();
  const [picked, setPicked] = useState<Record<string, string>>({});
  const [inspectGroup, setInspectGroup] = useState<DuplicateGroup | null>(null);
  const [busyIds, setBusyIds] = useState<string[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const [cliBusy, setCliBusy] = useState(false);
  const [cliResult, setCliResult] = useState<CliAuditResult | null>(null);
  const [methodById, setMethodById] = useState<Record<string, string>>({});
  // The moves made from this page that can still be undone from it, until closed or left.
  const [putAway, setPutAway] = useState<string[]>([]);
  const [undoing, setUndoing] = useState(false);

  // gcTime 0: a list kept from an earlier visit is never shown as the current one.
  const list = useQuery({ queryKey: LIST, queryFn: () => api.listDuplicates(), gcTime: 0 });
  const cli = useQuery({ queryKey: ["duplicates", "cli"], queryFn: () => api.cliAuditStatus() });
  const czkawkaAvailable = cli.data?.czkawka_cli;
  // The system report says whether any AI can compare files; without one the summary is plain.
  const report = useQuery({ queryKey: ["system", "check"], queryFn: () => api.systemCheck(false) });
  const module = report.data?.modules.find((m) => m.key === "duplicates");
  const aiCompare = !!module && !module.now.includes("plain summary (no AI)");

  // Groups keep their place while the page is open: one found during a scan goes to the end,
  // so that it never pushes another group's button under the pointer.
  const places = useRef(new Map<string, number>());
  const groups = useMemo(() => {
    const seen = places.current;
    for (const g of list.data ?? []) if (!seen.has(g.id)) seen.set(g.id, seen.size);
    return [...(list.data ?? [])].sort((a, b) => seen.get(a.id)! - seen.get(b.id)!);
  }, [list.data]);

  // The copy to keep stays what was first shown, or what was chosen, however often the list loads.
  useEffect(() => {
    setPicked((prev) => {
      const next = { ...prev };
      for (const g of list.data ?? []) if (g.canonical_asset_id) next[g.id] ??= g.canonical_asset_id;
      return next;
    });
  }, [list.data]);
  const keepOf = (g: DuplicateGroup) =>
    g.members.some((m) => m.asset_id === picked[g.id]) ? picked[g.id] : (g.canonical_asset_id ?? undefined);

  /** Loads the list anew and waits for it. A failure stays with the query, for the amber box. */
  const latestLook = useRef<Promise<unknown>>(Promise.resolve());
  const lookAgain = async () => {
    latestLook.current = queryClient
      .cancelQueries({ queryKey: LIST })
      // gcTime 0 here too: a fetch without it would give the list the default time in the cache.
      .then(() => queryClient.fetchQuery({ queryKey: LIST, queryFn: () => api.listDuplicates(), staleTime: 0, gcTime: 0 }))
      .catch(() => undefined);
    // Another action's newer look replaces this one: wait for that one.
    let waited;
    do {
      waited = latestLook.current;
      await waited;
    } while (waited !== latestLook.current);
  };

  /** A group's buttons stay locked until the list has been loaded again. */
  const act = async (groupId: string, fn: () => Promise<void>) => {
    setBusyIds((ids) => [...ids, groupId]);
    try {
      await fn();
    } finally {
      await lookAgain();
      setBusyIds((ids) => ids.filter((id) => id !== groupId));
    }
  };
  const showError = (e: unknown) => setNotice(errorMessage(e));

  const handleClaudeDiff = (groupId: string) =>
    act(groupId, async () => {
      const res = await api.diffDuplicate(groupId);
      const used = res.method === "saved" ? res.original_method : res.method;
      if (used) setMethodById((prev) => ({ ...prev, [groupId]: used }));
      setNotice("Summary updated.");
    }).catch(showError);

  /** The files shown when the button was pressed go along: one that joined since stops the move. */
  const resolve = async (group: DuplicateGroup, keepId: string) => {
    try {
      const done = await api.resolveDuplicate(group.id, keepId, group.members.map((m) => m.asset_id));
      setPutAway((ids) => [...ids, ...done.audit_ids]);
      return done;
    } finally {
      // A refused request may have moved some too. This page's own list is loaded again by `act`.
      void filesMoved(queryClient, ["duplicates"]);
    }
  };

  /** The same undo as Record of file moves, for each file. What is refused stays offered. */
  const handleUndo = async () => {
    setUndoing(true);
    setNotice(null);
    const left: string[] = [];
    let refusal = "";
    for (const id of [...putAway].reverse()) {
      try {
        await api.rollbackAudit(id);
      } catch (e) {
        left.unshift(id);
        refusal = errorMessage(e);
      }
    }
    setPutAway(left);
    setUndoing(false);
    setNotice(
      left.length
        ? `${refusal} For that one, see Inbox & Smart Rules, Record of file moves.`
        : "Put back. The files are where they were."
    );
    void filesMoved(queryClient, ["duplicates"]);
    await lookAgain();
  };

  const handleResolve = (group: DuplicateGroup, keepId: string | undefined) => {
    if (!keepId) return;
    act(group.id, async () => {
      await resolve(group, keepId);
      setNotice(null);
    }).catch(showError);
  };

  const handleIgnore = (groupId: string) =>
    act(groupId, async () => {
      await api.ignoreDuplicate(groupId);
      setNotice("All of them are kept. Nothing was moved.");
    }).catch(showError);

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
      {list.isRefetchError && (
        <div role="alert" className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-4 py-2 text-sm text-amber-200">
          Could not refresh ({errorMessage(list.error)}). What you see may be old.
        </div>
      )}
      {putAway.length > 0 && (
        <div role="status" className="flex flex-wrap items-center gap-3 rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-sm text-indigo-200">
          <span>
            {putAway.length === 1 ? "1 file is" : `${putAway.length} files are`} in Quarantine. {UNDO}
          </span>
          <button
            type="button"
            disabled={undoing}
            onClick={handleUndo}
            className="rounded-lg bg-indigo-600 px-3 py-1 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {undoing ? "Undoing…" : "Undo"}
          </button>
          <button type="button" onClick={() => setPutAway([])} className="ml-auto text-xs text-indigo-300 hover:text-white">
            Close
          </button>
        </div>
      )}
      {(notice ?? list.isLoadingError) && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-sm text-indigo-200">
          {notice || errorMessage(list.error)}
        </div>
      )}

      {list.data && groups.length === 0 && (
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
                <span className="rounded-sm bg-white/6 px-2 py-0.5 font-mono text-xs font-medium text-sky-300">
                  {g.match_type}
                </span>
                <span className="font-mono text-xs text-slate-400 tabular-nums">
                  Similarity {(g.similarity_score * 100).toFixed(1)}%
                  {!g.pdf_of && <> · Reclaimable {formatBytes(g.reclaimable_bytes)}</>}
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
                    disabled={busyIds.includes(g.id)}
                    onClick={() => handleClaudeDiff(g.id)}
                    className="inline-flex items-center gap-1 rounded-xl border border-violet-500/40 bg-violet-500/10 px-3 py-1.5 text-xs text-violet-200 hover:bg-violet-500/20 disabled:opacity-50"
                  >
                    <Sparkles className="h-3.5 w-3.5" />{" "}
                    {aiCompare ? "Compare with AI" : "Summarise differences"}
                  </button>
                )}
                <button
                  type="button"
                  disabled={busyIds.includes(g.id)}
                  onClick={() => handleIgnore(g.id)}
                  className={`inline-flex items-center gap-1 rounded-xl px-3 py-1.5 text-xs disabled:opacity-50 ${
                    g.pdf_of
                      ? "order-first bg-emerald-600 font-medium text-white hover:bg-emerald-500"
                      : "border border-white/10 bg-white/4 text-slate-300 hover:bg-white/8"
                  }`}
                >
                  <XCircle className="h-3.5 w-3.5" /> {g.pdf_of ? "Keep both" : "Keep all"}
                </button>
                <button
                  type="button"
                  disabled={busyIds.includes(g.id)}
                  onClick={() => handleResolve(g, keepOf(g))}
                  className={`inline-flex items-center gap-1 rounded-xl px-3 py-1.5 text-xs disabled:opacity-50 ${
                    g.pdf_of
                      ? "border border-amber-500/40 text-amber-200 hover:bg-amber-500/10"
                      : "bg-amber-600 font-medium text-white hover:bg-amber-500"
                  }`}
                >
                  <Trash2 className="h-3.5 w-3.5" />{" "}
                  {g.pdf_of
                    ? "Keep the chosen one, put the other in Quarantine"
                    : "Keep the chosen one, put the others in Quarantine"}
                </button>
              </div>
            </div>

            {g.pdf_of && (
              <p className="mb-3 text-sm text-emerald-200">Looks like a PDF of this {g.pdf_of} file.</p>
            )}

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
                    keepOf(g) === m.asset_id
                      ? "border-emerald-500/60 bg-emerald-500/10"
                      : "surface-inset hover:border-white/15"
                  }`}
                >
                  <div className="flex items-center gap-3">
                    <input
                      type="radio"
                      name={`group-${g.id}`}
                      checked={keepOf(g) === m.asset_id}
                      onChange={() => setPicked((prev) => ({ ...prev, [g.id]: m.asset_id }))}
                    />
                    {(g.match_type === "NEAR_IMAGE" || isImageFilename(m.filename)) && (
                      <img
                        src={`/api/assets/${encodeURIComponent(m.asset_id)}/thumbnail`}
                        alt=""
                        loading="lazy"
                        onError={(e) => {
                          e.currentTarget.style.display = "none";
                        }}
                        className="h-10 w-10 shrink-0 rounded-sm border border-white/10 bg-slate-900 object-cover"
                      />
                    )}
                    <div>
                      <div className="font-medium text-white"><PathText value={m.filename} /></div>
                      <div className="font-mono text-[11px] text-slate-400"><PathText value={m.full_path} /></div>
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
              Deep Media &amp; Integrity Audit (czkawka add-on)
            </h2>
            <span
              className={`rounded px-2 py-0.5 font-mono text-[10px] ${
                czkawkaAvailable
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-slate-800 text-slate-400"
              }`}
            >
              {czkawkaAvailable ? "Installed" : "Optional add-on not installed"}
            </span>
          </div>
          <div className="flex flex-wrap gap-2 text-xs">
            <button
              type="button"
              disabled={cliBusy}
              onClick={() => handleCliAudit("similar_videos")}
              className="rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-slate-200 hover:bg-white/8 disabled:opacity-50"
            >
              Similar Videos
            </button>
            <button
              type="button"
              disabled={cliBusy}
              onClick={() => handleCliAudit("broken_files")}
              className="rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-slate-200 hover:bg-white/8 disabled:opacity-50"
            >
              Corrupt Files
            </button>
            <button
              type="button"
              disabled={cliBusy}
              onClick={() => handleCliAudit("bad_extensions")}
              className="rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-slate-200 hover:bg-white/8 disabled:opacity-50"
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
          onKeepBoth={
            inspectGroup.pdf_of
              ? async () => {
                  await handleIgnore(inspectGroup.id);
                  setInspectGroup(null);
                }
              : undefined
          }
          // The window shows two files: with more, keeping one here would move an unseen one too.
          onKeepCanonical={
            inspectGroup.members.length === 2
              ? (keepId) =>
                  act(inspectGroup.id, async () => {
                    await resolve(inspectGroup, keepId);
                    setInspectGroup(null);
                    setNotice(null);
                  })
              : undefined
          }
        />
      )}
    </div>
  );
}
