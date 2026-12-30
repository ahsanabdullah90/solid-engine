import React, { useCallback, useEffect, useRef, useState } from "react";
import { PICKER_HINT, unquoted } from "./useFolderPicker";

/** What the move part says (backend `app/move_api.py`). It is not part of the app's API. */
export interface MoveStatus {
  question: "offer" | "confirm" | "resume" | "leave";
  step: string | null;
  old_folder: string | null;
  running: boolean;
  cancelling: boolean;
  can_cancel: boolean;
  problem: string | null;
  left_behind: string | null;
  left_behind_bytes: number;
  old_folder_gone: boolean;
  can_keep: boolean;
}

export const POLL_MS = 1500;

const STEPS: Record<string, string> = {
  marking: "Getting ready",
  dumping: "Saving a safety copy",
  copying: "Copying",
  verifying: "Comparing every file",
  trying: "Trying the copy",
  switched: "Starting Solid Engine",
  cancelling: "Cancelling",
};

type Answer = MoveStatus | "app" | "away";

/** "app": the app itself answers, or no move part does. "away": it is between the two. */
async function ask(): Promise<Answer> {
  try {
    // /api/health first: the app has no /api/move, and asking for it would log a 404 on every page.
    const health = await fetch("/api/health");
    const part = await health.json().catch(() => null);
    if (part?.status !== "moving") return "app";
    return (await (await fetch("/api/move")).json()) as MoveStatus;
  } catch {
    return "away";
  }
}

async function send(path: string, body?: object): Promise<{ ok: boolean; said: any }> {
  const reply = await fetch(`/api/move/${path}`, {
    method: "POST",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const said = await reply.json().catch(() => null);
  return { ok: reply.ok, said };
}

/**
 * Shows the question about an old copy's data while the installed app is asking it, and the app
 * itself otherwise. Once the move is settled the app starts and the page loads again.
 */
export default function MoveGate({
  children,
  reload = () => window.location.reload(),
}: {
  children: React.ReactNode;
  reload?: () => void;
}) {
  const [status, setStatus] = useState<MoveStatus | "starting" | "app" | null>(null);
  const moving = useRef(false);

  const look = useCallback(async () => {
    const answer = await ask();
    if (answer === "away") {
      // Nothing answers: an ordinary start says so itself; after the question, the app is coming.
      setStatus(moving.current ? "starting" : "app");
    } else if (answer === "app") {
      if (moving.current) reload();
      else setStatus("app");
    } else {
      moving.current = true;
      setStatus(answer);
    }
  }, [reload]);

  useEffect(() => {
    void look();
  }, [look]);

  const settled = status === "app";
  useEffect(() => {
    if (settled) return;
    const timer = setInterval(() => void look(), POLL_MS);
    return () => clearInterval(timer);
  }, [settled, look]);

  if (status === null) return null;
  if (status === "app") return <>{children}</>;
  if (status === "starting") {
    return (
      <Page title="Starting Solid Engine">
        <p>This can take a few minutes. This page comes back by itself. If it does not, start Solid Engine again.</p>
      </Page>
    );
  }
  return <Question status={status} changed={look} />;
}

function Page({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <main className="mx-auto flex min-h-screen max-w-2xl flex-col justify-center gap-4 p-6 text-sm text-slate-300">
      <h1 className="font-display text-xl font-bold text-white">{title}</h1>
      {children}
    </main>
  );
}

const BUTTON = "rounded-lg px-4 py-2 text-sm font-semibold disabled:opacity-50";
const MAIN = `${BUTTON} bg-sky-600 text-white`;
const OTHER = `${BUTTON} border border-slate-600 text-slate-200`;

function Question({ status, changed }: { status: MoveStatus; changed: () => Promise<void> }) {
  const [folder, setFolder] = useState("");
  const [models, setModels] = useState(true);
  const [fresh, setFresh] = useState(false);
  const [keep, setKeep] = useState(false);
  const [picking, setPicking] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const resumed = useRef(false);

  const act = useCallback(
    async (path: string, body?: object) => {
      setRefused(null);
      try {
        const { ok, said } = await send(path, body);
        if (!ok) setRefused(typeof said?.detail === "string" ? said.detail : "That did not work.");
      } catch {
        setRefused("Solid Engine did not answer. Try again.");
      }
      await changed();
    },
    [changed],
  );

  // A move cut off by a restart or a power cut goes on by itself, once.
  const cutOff =
    status.question === "resume" && !status.running && !status.problem && !status.old_folder_gone;
  useEffect(() => {
    if (cutOff && !resumed.current) {
      resumed.current = true;
      void act("resume");
    }
  }, [cutOff, act]);

  const choose = async () => {
    setPicking(true);
    setRefused(null);
    try {
      const { ok, said } = await send("pick");
      if (ok && said?.path) setFolder(said.path);
      else if (!ok) setRefused(said?.detail ?? "The folder window could not be opened.");
    } catch {
      setRefused("Solid Engine did not answer. Try again.");
    } finally {
      setPicking(false);
    }
  };

  const problem = refused ?? status.problem;
  const alert = problem && (
    <p role="alert" className="rounded-lg border border-amber-600/60 p-3 text-amber-200">
      {problem}
    </p>
  );

  const startFresh = fresh ? (
    <div className="flex flex-col gap-2 rounded-lg border border-slate-700 p-3">
      <p>
        Start with an empty app? The old copy's data is not brought in later, and the old app should
        not be used beside this one.
      </p>
      <div className="flex gap-2">
        <button type="button" className={MAIN} onClick={() => act("fresh", { confirmed: true })}>
          Yes, start fresh
        </button>
        <button type="button" className={OTHER} onClick={() => setFresh(false)}>
          Go back
        </button>
      </div>
    </div>
  ) : (
    <button type="button" className={`${OTHER} self-start`} onClick={() => setFresh(true)}>
      Start fresh
    </button>
  );

  const keepCopy = keep ? (
    <div className="flex flex-col gap-2 rounded-lg border border-slate-700 p-3">
      <p>
        The old copy cannot be asked whether it was used since the move. Anything done there after
        the copy was made is not here. Keep the data as copied?
      </p>
      <div className="flex gap-2">
        <button type="button" className={MAIN} onClick={() => act("keep", { confirmed: true })}>
          Yes, keep it
        </button>
        <button type="button" className={OTHER} onClick={() => setKeep(false)}>
          Go back
        </button>
      </div>
    </div>
  ) : (
    <button type="button" className={`${MAIN} self-start`} onClick={() => setKeep(true)}>
      Keep the data copied here
    </button>
  );

  if (status.question === "leave") {
    return (
      <Page title="From here there is no way back">
        <p>
          Your database lives in a folder of its own, which both copies use. Once this app has
          started on it, the move cannot be cancelled and the old folder stays stopped.
        </p>
        {alert}
        <div className="flex gap-2">
          <button
            type="button"
            className={MAIN}
            disabled={status.running}
            onClick={() => act("leave")}
          >
            Go on
          </button>
          <button type="button" className={OTHER} onClick={() => act("cancel")}>
            Cancel the move
          </button>
        </div>
      </Page>
    );
  }

  if (status.question === "resume") {
    const step = status.cancelling ? "Cancelling" : STEPS[status.step ?? ""] ?? "Working";
    return (
      <Page title="Bringing your data over">
        {status.old_folder && <p>From {status.old_folder}</p>}
        {status.running && (
          <p role="status">
            {step}. This can take a long time for a large library. Keep this computer on.
          </p>
        )}
        {alert}
        <div className="flex gap-2">
          {!status.running && !status.old_folder_gone && (
            <button type="button" className={MAIN} onClick={() => act("resume")}>
              Try again
            </button>
          )}
          {status.can_cancel && !status.cancelling && (
            <button type="button" className={OTHER} onClick={() => act("cancel")}>
              Cancel
            </button>
          )}
        </div>
        {status.can_keep && keepCopy}
        {status.old_folder_gone && startFresh}
      </Page>
    );
  }

  const begun = status.question === "confirm" ? status.old_folder : null;
  const wanted = begun ?? unquoted(folder).trim();
  return (
    <Page title="Bring your data from the old folder?">
      <p>
        If you ran Solid Engine from a folder before, it can copy that copy's database, settings and
        stored keys here. Add-ons must be installed again. The copy needs as much free space on this
        computer as that data takes.
      </p>
      <p>
        Close the old app first. Its files and settings are kept. A safety copy of its database is
        made first. It no longer starts once you accept the move.
      </p>
      {status.left_behind && (
        <p>
          The half copy of the cancelled move is in {status.left_behind} (
          {Math.round(status.left_behind_bytes / 1024 ** 2)} MB). It holds your database and secrets;
          you may delete it.
        </p>
      )}
      {begun ? (
        <p>You began a move from {begun}. Nothing goes on until you say so.</p>
      ) : (
        <label className="flex flex-col gap-1">
          Old folder
          <span className="flex gap-2">
            <input
              className="flex-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100"
              value={folder}
              onChange={(event) => setFolder(event.target.value)}
            />
            <button type="button" className={OTHER} onClick={choose} disabled={picking}>
              Choose folder
            </button>
          </span>
          {picking && <span className="text-slate-400">{PICKER_HINT}</span>}
        </label>
      )}
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={models} onChange={(event) => setModels(event.target.checked)} />
        Copy the AI models too (larger, but nothing to download again)
      </label>
      {alert}
      <div className="flex gap-2">
        <button
          type="button"
          className={MAIN}
          disabled={!wanted || status.running}
          onClick={() => act("begin", { folder: wanted, models })}
        >
          Bring my data
        </button>
        {begun && (
          <button type="button" className={OTHER} onClick={() => act("cancel")}>
            Cancel
          </button>
        )}
      </div>
      {!begun && startFresh}
    </Page>
  );
}
