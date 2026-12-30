import { useEffect, useState } from "react";
import PathText from "./PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, History, RotateCcw, X } from "lucide-react";
import { api, AuditLogEntry, errorMessage } from "../api/client";
import { confirmMoveChanged, confirmMoveElsewhere, confirmRollback } from "./confirmRollback";
import { useUndo } from "./useUndo";
import { auditTitle } from "./useModules";
import { filesMoved } from "../api/liveEvents";

const PAGE = 200;
const FOR_GOOD = ["PERMANENT_PURGE", "PURGE_STARTED", "PURGE_MISSING"];
const listOf = (e: AuditLogEntry) => (typeof e.details?.move_set === "string" ? e.details.move_set : null);

/** History and undo: every recorded action and everything sent out, newest first. */
export default function AuditDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  // Nothing is kept while it is closed, so it never opens with an old list.
  return open ? <AuditTrail onClose={onClose} /> : null;
}

function AuditTrail({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const [limit, setLimit] = useState(PAGE);
  const query = useQuery({ queryKey: ["inbox", "audit", limit], queryFn: () => api.auditLog(limit), gcTime: 0 });
  const sentQuery = useQuery({
    queryKey: ["inbox", "sent", limit],
    queryFn: () => api.sentRecords(`limit=${limit}`),
    gcTime: 0,
  });
  const entries = query.data ?? [];
  const sent = sentQuery.data?.items ?? [];
  // A list that was cut off must not be read as "nothing else happened then": both stop there.
  const oldest = (list: { created_at: string }[], cut: boolean) => (cut && list.length ? list[list.length - 1].created_at : "");
  const from = [oldest(entries, entries.length >= limit), oldest(sent, (sentQuery.data?.total ?? 0) > sent.length)].sort()[1];
  const rows = [
    ...entries.map((e) => ({ at: e.created_at, entry: e, send: null })),
    ...sent.map((s) => ({ at: s.created_at, entry: null, send: s })),
  ]
    .filter((r) => r.at >= from)
    .sort((a, b) => b.at.localeCompare(a.at));
  // The newest move of each list still to undo carries the button for the whole list.
  const listButton = new Map<string, string>();
  for (const e of entries) {
    const set = listOf(e);
    if (set && e.reversible && !e.reverted_at && !listButton.has(set)) listButton.set(set, e.id);
  }
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const { changed, elsewhere, undo } = useUndo();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const reload = () =>
    Promise.allSettled([filesMoved(client), client.invalidateQueries({ queryKey: ["proposals"] })]);

  const rollback = async (entry: AuditLogEntry, accept?: string[], place?: string) => {
    const agreed = place ? confirmMoveElsewhere(entry, place, Boolean(accept)) : accept ? confirmMoveChanged(entry) : confirmRollback(entry);
    if (!agreed) return;
    setBusyId(entry.id);
    setNotice(null);
    try {
      await undo(entry, accept, place);
      setNotice("Undone. The file is back in its original place.");
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      await reload();
      setBusyId(null);
    }
  };

  const undoList = async (set: string, entry: AuditLogEntry) => {
    if (!window.confirm("Put every file of this list back where it was, the last move first?")) return;
    setBusyId(entry.id);
    setNotice(null);
    try {
      let list = await api.undoMoveSet(set);
      while (list.status === "UNDOING") {
        await new Promise((done) => setTimeout(done, 700));
        list = await api.getMoveSet(set);
      }
      setNotice(list.detail ?? "Done.");
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      await reload();
      setBusyId(null);
    }
  };

  const exportJson = () => {
    const blob = new Blob([JSON.stringify(entries, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `solid-engine-audit-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-black/60 backdrop-blur-xs" onClick={onClose} />
      <aside className="relative flex h-full w-full max-w-md flex-col border-l border-white/10 bg-[#0a0e17] shadow-2xl">
        <div className="flex items-center justify-between border-b border-white/[0.07] px-4 py-3">
          <h2 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <History className="h-4 w-4 text-indigo-400" /> History and undo
          </h2>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={entries.length === 0}
              onClick={exportJson}
              className="flex items-center gap-1 rounded-lg border border-white/10 bg-white/4 px-2.5 py-1 text-[11px] text-slate-200 hover:bg-white/8 disabled:opacity-50"
            >
              <Download className="h-3 w-3" /> Export JSON
            </button>
            <button type="button" onClick={onClose} aria-label="Close audit trail" className="rounded-sm p-1 text-slate-400 hover:text-white">
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
        {notice && <div className="border-b border-white/[0.07] bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">{notice}</div>}
        <div className="flex-1 space-y-1.5 overflow-y-auto p-3 scrollbar-thin">
          {query.isError && (
            <div role="alert" className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
              {query.isRefetchError ? "Could not refresh" : "Could not load"} the audit trail ({errorMessage(query.error)}).
              {query.isRefetchError && " What you see may be old."}{" "}
              <button type="button" onClick={() => void reload()} className="underline">
                Try again
              </button>
            </div>
          )}
          {!query.data && !query.isError && <div className="p-3 text-xs text-slate-400">Loading…</div>}
          {sentQuery.isError && (
            <div role="alert" className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
              What was sent out could not be loaded, so it is not all shown here.
            </div>
          )}
          {query.data && sentQuery.data && rows.length === 0 && (
            <div className="p-3 text-xs text-slate-400">No recorded actions yet.</div>
          )}
          {rows.map(({ entry: e, send }) =>
            send ? (
              <div key={send.id} className="surface-inset rounded-xl p-2.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-semibold text-slate-100">
                    {send.outcome === "not_sent" ? "Did not send to" : "Sent to"} {send.service}
                  </span>
                  <span className="font-mono text-[10px] text-slate-500">{new Date(send.created_at).toLocaleString()}</span>
                </div>
                <div className="mt-0.5 truncate text-[10px] text-slate-400" dir="auto" title={send.file_names.join(", ")}>
                  {send.file_names.join(", ")}
                </div>
                {send.outcome !== "not_sent" && <div className="mt-1 text-right text-[10px] text-slate-500">cannot be undone</div>}
              </div>
            ) : (
            <div key={e.id} className="surface-inset rounded-xl p-2.5 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-[11px] font-semibold text-slate-100">{auditTitle(e)}</span>
                <span className="font-mono text-[10px] text-slate-500">{new Date(e.created_at).toLocaleString()}</span>
              </div>
              {(e.source_path || e.dest_path) && (
                <div className="mt-0.5 truncate font-mono text-[10px] text-slate-400" title={`${e.source_path ?? ""} → ${e.dest_path ?? ""}`}>
                  <PathText value={e.source_path ?? ""} />
                  {e.dest_path && e.dest_path !== e.source_path && (
                    <>
                      {" → "}
                      <PathText value={e.dest_path} />
                    </>
                  )}
                </div>
              )}
              <div className="mt-1 flex flex-wrap justify-end gap-1">
                {FOR_GOOD.includes(e.action_type) && <span className="text-[10px] text-slate-500">cannot be undone</span>}
                {listOf(e) && listButton.get(listOf(e)!) === e.id && (
                  <button
                    type="button"
                    disabled={busyId !== null || query.isRefetchError}
                    onClick={() => undoList(listOf(e)!, e)}
                    className="rounded-md border border-amber-400/30 px-2 py-0.5 text-[10px] font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-50"
                  >
                    Undo the whole list
                  </button>
                )}
                {e.reverted_at ? (
                  <span className="font-mono text-[10px] text-slate-500">undone</span>
                ) : e.reversible ? (
                  <button
                    type="button"
                    disabled={busyId !== null || query.isRefetchError}
                    onClick={() => rollback(e)}
                    className="flex items-center gap-1 rounded-md border border-amber-400/30 bg-amber-500/10 px-2 py-0.5 text-[10px] font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-50"
                  >
                    <RotateCcw className="h-3 w-3" /> {busyId === e.id ? "Undoing…" : "Undo"}
                  </button>
                ) : null}
                {!e.reverted_at && changed[e.id] && !elsewhere[e.id] && (
                  <button
                    type="button"
                    disabled={busyId !== null || query.isRefetchError}
                    onClick={() => rollback(e, changed[e.id])}
                    className="rounded-md border border-amber-400/30 px-2 py-0.5 text-[10px] font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-50"
                  >
                    Move the current version back
                  </button>
                )}
              </div>
              {!e.reverted_at && elsewhere[e.id] && (
                <div className="mt-1 text-[10px] text-amber-200">
                  Now at <span><PathText value={elsewhere[e.id]} /></span>
                  <button
                    type="button"
                    disabled={busyId !== null || query.isRefetchError}
                    onClick={() => rollback(e, changed[e.id], elsewhere[e.id])}
                    className="ml-2 rounded-md border border-amber-400/30 px-2 py-0.5 font-medium hover:bg-amber-500/20 disabled:opacity-50"
                  >
                    Move it back from there
                  </button>
                </div>
              )}
            </div>
            )
          )}
          {(entries.length >= limit || (sentQuery.data?.total ?? 0) > sent.length) && (
            <button type="button" onClick={() => setLimit(limit + PAGE)} className="w-full py-2 text-xs text-indigo-300 underline">
              Show older
            </button>
          )}
        </div>
      </aside>
    </div>
  );
}
