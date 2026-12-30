import { useEffect, useRef, useState } from "react";
import PathText from "./PathText";
import { api, errorMessage, MoveLine, MoveSet } from "../api/client";

/** Why a line cannot be ticked, or why it stopped the whole list. */
const REASONS: Record<string, string> = {
  FILE_MISSING: "The file is not there any more",
  FILE_CHANGED: "The file changed since it was proposed",
  FILE_NOT_READABLE: "The file cannot be read. It may be open in another program",
  DESTINATION_NOT_ALLOWED: "The destination is not in a watched folder",
  ALREADY_THERE: "The file is already there",
  DESTINATION_EXISTS: "A file with that name is already there",
  SAME_DESTINATION: "Another line would get the same name",
  TARGET_GONE: "What it would be filed under was deleted",
  TARGET_CHANGED: "What it would be filed under was renamed",
  PROPOSAL_CHANGED: "The proposal changed",
  ALREADY_ANSWERED: "Already answered",
};

const RESULTS: Record<string, string> = {
  MOVED: "Moved",
  CHANGED: "Changed",
  FAILED: "Not moved",
  NOT_STARTED: "Not started",
  UNCHECKED: "Will be checked at the next start",
  UNDONE: "Put back",
  LEFT: "Not put back",
};

const running = (list: MoveSet) => list.status === "RUNNING" || list.status === "UNDOING";

const toUndo = (list: MoveSet) =>
  list.lines.filter((l) => l.result === "MOVED" && l.undo_result !== "UNDONE").length;

/** The same move, shown again: its tick may be kept. */
const same = (a: MoveLine, b: MoveLine) =>
  a.proposal_id === b.proposal_id &&
  a.source_path === b.source_path &&
  a.destination === b.destination &&
  a.size_bytes === b.size_bytes &&
  a.target_name === b.target_name;

interface Props {
  /** How many moves wait for an answer. */
  waiting: number;
  disabled: boolean;
  /** Files moved or went back, so the lists around this one are old. */
  onChanged: () => unknown;
}

/** Several waiting moves approved in one step, and undone as one. */
export default function MoveSetPanel({ waiting, disabled, onChanged }: Props) {
  const [list, setList] = useState<MoveSet | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<{ text: string; lines: MoveLine[] } | null>(null);
  const [retry, setRetry] = useState(0);
  const asked = useRef(false); // a list asked for here wins over the one found on load

  // After a reload: the list still running, or the last one that can be undone.
  useEffect(() => {
    let gone = false;
    api
      .latestMoveSet()
      .then((found) => {
        if (!gone && !asked.current && found && (running(found) || toUndo(found))) setList(found);
      })
      .catch((e) => !gone && setError(errorMessage(e)));
    return () => {
      gone = true;
    };
  }, []);

  const show = (fresh: MoveSet, keep?: MoveLine[]) => {
    const free = fresh.lines.filter((l) => !l.note);
    const kept = keep ? free.filter((l) => keep.some((k) => same(k, l))) : free;
    setTicked(new Set(kept.map((l) => l.id)));
    setList(fresh);
  };

  /** What the server says about the list being worked on. */
  const settle = async (next: MoveSet) => {
    if (running(next)) {
      setList(next);
      return;
    }
    onChanged();
    if (next.status !== "REFUSED") {
      setList(next);
      return;
    }
    // Nothing moved. A new list, with the ticks of the files that did not change. The old one
    // stays until the new one is here: clearing it first would hide an error from the request.
    let fresh: MoveSet;
    try {
      fresh = await api.createMoveSet();
    } catch (e) {
      setList(next);
      setError(`${next.detail ?? "Nothing was moved."} A new list could not be loaded: ${errorMessage(e)}`);
      return;
    }
    setRefusal({ text: next.detail ?? "Nothing was moved.", lines: next.lines.filter((l) => l.result === "CHANGED") });
    show(
      fresh,
      next.lines.filter((l) => l.ticked && l.result !== "CHANGED")
    );
  };

  useEffect(() => {
    if (!list || !running(list)) return;
    let gone = false;
    const timer = window.setTimeout(() => {
      api
        .getMoveSet(list.id)
        .then(async (next) => {
          if (gone) return;
          setError(null);
          await settle(next);
        })
        .catch((e) => {
          if (gone) return;
          setError(errorMessage(e));
          setRetry((n) => n + 1); // asked again after the same wait
        });
    }, 1000);
    return () => {
      gone = true;
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list, retry]);

  const act = async (fn: () => Promise<void>) => {
    asked.current = true;
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const load = () =>
    act(async () => {
      setRefusal(null);
      show(await api.createMoveSet());
    });

  const approve = (open: MoveSet) =>
    act(async () => {
      setRefusal(null);
      await settle(await api.decideMoveSet(open.id, open.fingerprint, [...ticked]));
    });

  const undo = (done: MoveSet) => {
    if (!window.confirm(`Put ${toUndo(done)} file(s) from this list back where they were?`)) return;
    void act(async () => settle(await api.undoMoveSet(done.id)));
  };

  const tick = (id: string) =>
    setTicked((now) => {
      const next = new Set(now);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  if (!list && !waiting && !error && !refusal) return null;
  const open = list?.status === "OPEN";

  return (
    <div className="surface-card rounded-2xl p-5">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-display text-sm font-bold text-white">Approve several moves at once</h2>
        <div className="flex gap-2 text-xs">
          {waiting > 0 && !(list && running(list)) && (
            <button
              type="button"
              disabled={disabled || busy}
              onClick={() => void load()}
              className="rounded-xl border border-white/15 px-3 py-1.5 text-slate-200 hover:bg-white/10 disabled:opacity-50"
            >
              {open ? "Load the list again" : "List the waiting moves"}
            </button>
          )}
          {list && !running(list) && (
            <button
              type="button"
              onClick={() => setList(null)}
              className="rounded-xl border border-white/10 px-3 py-1.5 text-slate-400 hover:bg-white/10"
            >
              Close
            </button>
          )}
        </div>
      </div>

      {error && (
        <p role="alert" className="mb-2 text-xs text-rose-200">
          {error}
        </p>
      )}
      {refusal && (
        <div role="alert" className="mb-2 text-xs text-amber-200">
          <p>{refusal.text} This is a new list. Check the ticks before you approve.</p>
          <ul>
            {refusal.lines.map((l) => (
              <li key={l.id}>
                <PathText value={l.source_path} />: {REASONS[l.detail ?? ""] ?? l.detail}
              </li>
            ))}
          </ul>
        </div>
      )}
      {list && running(list) && (
        <p role="status" className="mb-2 text-xs text-slate-300">
          {list.status === "RUNNING" ? "Moving files…" : "Putting files back…"}
        </p>
      )}
      {list && !running(list) && list.detail && <p className="mb-2 text-xs text-slate-300">{list.detail}</p>}

      {list && (
        <>
          {list.lines.length === 0 && <p className="text-xs text-slate-400">No move is waiting.</p>}
          <ul className="max-h-96 space-y-2 overflow-y-auto">
            {list.lines.map((l) => (
              <li key={l.id} className={`surface-inset rounded-xl p-3 text-xs ${l.note ? "opacity-60" : ""}`}>
                <label className="flex items-start gap-2">
                  <input
                    type="checkbox"
                    aria-label={`Move ${l.source_path}`}
                    checked={open ? ticked.has(l.id) : l.ticked}
                    disabled={!open || busy || !!l.note}
                    onChange={() => tick(l.id)}
                  />
                  <span className="min-w-0 flex-1 break-all">
                    <span className="block font-mono text-slate-300">From: <PathText value={l.source_path} /></span>
                    <span className="block font-mono text-emerald-200">To: <PathText value={l.destination} /></span>
                    {l.target_name && (
                      <span className="block text-emerald-300">
                        Files under {l.target_name}
                        {l.target_private && (
                          <span className="ml-1 rounded-sm bg-rose-500/20 px-1.5 text-rose-200">private</span>
                        )}
                      </span>
                    )}
                    {l.note && <span className="block text-amber-200">{REASONS[l.note] ?? l.note}</span>}
                    {l.result && (
                      <span className="block text-slate-200">
                        {RESULTS[l.result] ?? l.result}
                        {l.detail && `: ${REASONS[l.detail] ?? l.detail}`}
                      </span>
                    )}
                    {l.undo_result && (
                      <span className="block text-slate-200">
                        {RESULTS[l.undo_result] ?? l.undo_result}
                        {l.undo_detail && `: ${l.undo_detail}`}
                      </span>
                    )}
                  </span>
                </label>
              </li>
            ))}
          </ul>
          {list.left_out > 0 && (
            <p className="mt-2 text-xs text-amber-200">
              {list.left_out} more waiting move(s) are not in this list.
            </p>
          )}
          {open && (
            <button
              type="button"
              disabled={disabled || busy || ticked.size === 0}
              onClick={() => void approve(list)}
              className="mt-3 rounded-xl bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
            >
              Move {ticked.size} file(s)
            </button>
          )}
          {!open && !running(list) && toUndo(list) > 0 && (
            <button
              type="button"
              disabled={disabled || busy}
              onClick={() => undo(list)}
              className="mt-3 rounded-xl border border-white/15 px-3 py-1.5 text-xs text-slate-200 hover:bg-white/10 disabled:opacity-50"
            >
              Undo this set
            </button>
          )}
        </>
      )}
    </div>
  );
}
