import React, { useEffect, useState } from "react";
import type { components } from "../api/schema";

type MoveCheck = components["schemas"]["MoveCheck"];

const BUTTON = "rounded-lg px-3 py-1.5 text-sm font-semibold disabled:opacity-50";
const MAIN = `${BUTTON} bg-sky-600 text-white`;
const OTHER = `${BUTTON} border border-slate-600 text-slate-200`;

export const RESTART_POLL_MS = 2000;

/**
 * After a move to the installed app's own data folder: accept it or go back, while nothing writes;
 * then, once, what is left of the old copy. Shows nothing in a copy that never moved.
 */
export default function MoveBand({ reload = () => window.location.reload() }: { reload?: () => void }) {
  const [move, setMove] = useState<MoveCheck | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    void fetch("/api/move/check")
      .then(async (reply) => setMove(reply.ok ? await reply.json() : null))
      .catch(() => setMove(null));
  }, []);

  // The app goes away and comes back, or the move screen does: then the page is loaded again.
  useEffect(() => {
    if (!restarting) return;
    let wasAway = false;
    const timer = setInterval(() => {
      void fetch("/api/health")
        .then(async (reply) => {
          const part = await reply.json().catch(() => null);
          if (wasAway || part?.status === "moving") reload();
        })
        .catch(() => {
          wasAway = true;
        });
    }, RESTART_POLL_MS);
    return () => clearInterval(timer);
  }, [restarting, reload]);

  const answer = async (path: "accept" | "cancel") => {
    setProblem(null);
    try {
      const reply = await fetch(`/api/move/${path}`, { method: "POST" });
      if (reply.ok) setRestarting(true);
      else setProblem((await reply.json().catch(() => null))?.detail ?? "That did not work.");
    } catch {
      setProblem("Solid Engine did not answer. Try again.");
    }
  };

  const dismiss = async () => {
    await fetch("/api/move/dismiss", { method: "POST" }).catch(() => undefined);
    setMove(null);
  };

  if (!move?.state) return null;
  return (
    <section
      aria-label="Moving your data"
      className="flex flex-col gap-2 border-b border-sky-800 bg-sky-950/60 px-4 py-3 text-sm text-slate-200 lg:px-6"
    >
      {restarting ? (
        <p role="status">Restarting Solid Engine. This page comes back by itself.</p>
      ) : move.state === "check" ? (
        <>
          <p>
            <strong>Your data is here. Look around: nothing changes until you accept.</strong> New
            files are not read and changes are refused meanwhile. Do not delete or start the old folder
            before you accept.
          </p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={MAIN} onClick={() => answer("accept")}>
              Accept the move
            </button>
            {move.can_cancel && !cancelling && (
              <button type="button" className={OTHER} onClick={() => setCancelling(true)}>
                Cancel the move
              </button>
            )}
          </div>
          {cancelling && (
            <p className="flex flex-wrap items-center gap-2">
              Go back to the old folder? The copy made here is not used.
              <button type="button" className={OTHER} onClick={() => answer("cancel")}>
                Yes, cancel
              </button>
              <button type="button" className={OTHER} onClick={() => setCancelling(false)}>
                Go back
              </button>
            </p>
          )}
        </>
      ) : (
        <>
          <p>
            The move is finished. The old copy was in {move.old_folder}. If it is still there, it
            holds a second copy of your settings (.env) and stored keys. You may delete it, but
            only after a first backup from this new place has run.
          </p>
          {move.unopened_secrets && move.unopened_secrets.length > 0 && (
            <p>
              These stored keys could not be opened in either copy, so enter them again:{" "}
              {move.unopened_secrets.join(", ")}.
            </p>
          )}
          <button type="button" className={`${OTHER} self-start`} onClick={dismiss}>
            Close
          </button>
        </>
      )}
      {problem && (
        <p role="alert" className="text-amber-200">
          {problem}
        </p>
      )}
    </section>
  );
}
