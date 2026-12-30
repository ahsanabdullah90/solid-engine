import { useEffect, useState } from "react";
import PathText from "./PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, History, RotateCcw, X } from "lucide-react";
import { api, AuditLogEntry, errorMessage } from "../api/client";
import { confirmMoveChanged, confirmRollback } from "./confirmRollback";
import { useUndo } from "./useUndo";
import { auditTitle } from "./useModules";
import { filesMoved } from "../api/liveEvents";

/** Global audit trail: every recorded action, with rollback for reversible moves and JSON export. */
export default function AuditDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  // Nothing is kept while it is closed, so it never opens with an old list.
  return open ? <AuditTrail onClose={onClose} /> : null;
}

function AuditTrail({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const query = useQuery({ queryKey: ["inbox", "audit", 200], queryFn: () => api.auditLog(200), gcTime: 0 });
  const entries = query.data ?? [];
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const { changed, undo } = useUndo();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const reload = () =>
    Promise.allSettled([filesMoved(client), client.invalidateQueries({ queryKey: ["proposals"] })]);

  const rollback = async (entry: AuditLogEntry, accept?: string[]) => {
    if (!(accept ? confirmMoveChanged(entry) : confirmRollback(entry))) return;
    setBusyId(entry.id);
    setNotice(null);
    try {
      await undo(entry, accept);
      setNotice("Rolled back. The file is back in its original place.");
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
            <History className="h-4 w-4 text-indigo-400" /> Global Audit Trail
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
          {query.data && entries.length === 0 && <div className="p-3 text-xs text-slate-400">No recorded actions yet.</div>}
          {entries.map((e) => (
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
                {e.reverted_at ? (
                  <span className="font-mono text-[10px] text-slate-500">rolled back</span>
                ) : e.reversible ? (
                  <button
                    type="button"
                    disabled={busyId !== null || query.isRefetchError}
                    onClick={() => rollback(e)}
                    className="flex items-center gap-1 rounded-md border border-amber-400/30 bg-amber-500/10 px-2 py-0.5 text-[10px] font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-50"
                  >
                    <RotateCcw className="h-3 w-3" /> {busyId === e.id ? "Rolling back…" : "Rollback"}
                  </button>
                ) : null}
                {!e.reverted_at && changed[e.id] && (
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
            </div>
          ))}
        </div>
      </aside>
    </div>
  );
}
