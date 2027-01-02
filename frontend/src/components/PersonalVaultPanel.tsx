import React, { useEffect, useRef, useState } from "react";
import PathText from "./PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, errorMessage, formatBytes } from "../api/client";
import { SealedBackupCopies } from "./SealedBackupCopies";
import SwitchedOffNotice from "./SwitchedOffNotice";
import { useModules } from "./useModules";
import { filesMoved } from "../api/liveEvents";

/** This screen's queries, in the "vault" group. What is in the vault is kept apart, so that
 * locking can remove it from the cache. */
const ANY_STATUS = ["vault", "status"] as const; // this screen's and the sidebar badge's
const STATUS = ["vault", "status", "screen"] as const;
const CONTENT = ["vault", "content"] as const;

const BOX = {
  good: "border-emerald-700/60 bg-emerald-950/40 text-emerald-300",
  bad: "border-rose-700/60 bg-rose-950/40 text-rose-300",
  warn: "border-amber-700/60 bg-amber-950/30 text-amber-200",
};

function Message({ kind, children }: { kind: keyof typeof BOX; children: React.ReactNode }) {
  return (
    <div role={kind === "good" ? "status" : "alert"} className={`mt-3 rounded-lg border px-3 py-2 text-xs ${BOX[kind]}`}>
      {children}
    </div>
  );
}

export const PersonalVaultPanel: React.FC = () => {
  const client = useQueryClient();
  const modules = useModules();
  const sealing = modules.isOn("vault"); // off: nothing new is sealed; opening stays
  // gcTime 0: nothing from an earlier visit is shown. Asked again to see a lock made elsewhere.
  const statusQuery = useQuery({ queryKey: STATUS, queryFn: () => api.vaultStatus(true), gcTime: 0, refetchInterval: 10_000 });
  const status = statusQuery.data;
  const [passphrase, setPassphrase] = useState("");
  const [ttlSeconds, setTtlSeconds] = useState(900);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [closing, setClosing] = useState(false);
  // How many sealed files the passphrase typed here opens.
  const [opens, setOpens] = useState<{ opened: number; tried: number; newest_only?: boolean } | null>(null);
  const [, setExpiredAt] = useState(0);

  // Open only while the vault is known to be unlocked. A failed check is not knowing.
  const known = !!status && !statusQuery.isRefetchError;
  const until = status?.unlocked ? statusQuery.dataUpdatedAt + status.seconds_remaining * 1000 : 0;
  const open = known && !closing && Date.now() < until;

  const askAgain = () => client.invalidateQueries({ queryKey: ANY_STATUS });

  // The auto-lock: close on time, without waiting to be told.
  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(() => {
      setExpiredAt(Date.now());
      void client.invalidateQueries({ queryKey: ANY_STATUS });
    }, until - Date.now());
    return () => window.clearTimeout(timer);
  }, [open, until, client]);

  // What is no longer to be shown is removed from the cache too, not only hidden.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (!open) {
      client.removeQueries({ queryKey: CONTENT });
      if (wasOpen.current) {
        setNotice(null);
        setOpens(null);
      }
    } else {
      // Also when it was unlocked from elsewhere: nothing typed waits for the next lock.
      setPassphrase("");
    }
    wasOpen.current = open;
  }, [open, client]);

  // Switched off from somewhere else: the server has locked the vault, so close and ask.
  const wasSealing = useRef(false);
  useEffect(() => {
    if (!modules.ready) return;
    if (wasSealing.current && !sealing) {
      setClosing(true);
      void client.invalidateQueries({ queryKey: ANY_STATUS }).finally(() => setClosing(false));
    }
    wasSealing.current = sealing;
  }, [modules.ready, sealing, client]);

  const unlock = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      // Called directly: a query or mutation would keep the passphrase in the cache.
      const answer = await api.vaultUnlock(passphrase, ttlSeconds);
      setPassphrase("");
      setOpens(answer);
      await askAgain();
      setNotice("Vault unlocked in RAM. It will auto-lock when the timer expires.");
    } catch (err) {
      // Only the server's own sentence: other refusals can repeat what was typed.
      setError(err instanceof ApiError && err.status === 400 ? errorMessage(err) : "Could not unlock the vault.");
      await askAgain();
    } finally {
      setBusy(false);
    }
  };

  const lock = async () => {
    setBusy(true);
    setClosing(true); // everything shown goes at once, before the server answers
    setError(null);
    setNotice(null);
    let locked = true;
    try {
      await api.vaultLock();
    } catch {
      locked = false;
    }
    await askAgain();
    if (locked) setNotice("Vault locked and RAM key cleared.");
    else setError("Could not confirm the lock. The vault may still be open.");
    setClosing(false);
    setBusy(false);
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-5 text-slate-100 shadow-lg">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
        <div>
          <h2 className="text-lg font-semibold text-white">Encrypted Personal Vault</h2>
          <p className="text-xs text-slate-400">
            The passphrase is never stored. Originals are moved to quarantine, not deleted.
          </p>
        </div>
        <div className="flex items-center gap-3 text-xs">
          <span
            className={`rounded-full px-3 py-1 font-medium ${
              open ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"
            }`}
          >
            {open
              ? `Unlocked (${Math.ceil((until - Date.now()) / 60_000)}m left)`
              : closing || (!status && !statusQuery.isError)
                ? "Checking…"
                : known
                  ? "Locked"
                  : "State unknown"}
          </span>
          {(open || (!known && statusQuery.isError)) && (
            <button
              type="button"
              onClick={lock}
              disabled={busy}
              className="rounded-lg bg-slate-800 px-3 py-1.5 text-slate-200 hover:bg-slate-700 disabled:opacity-40"
            >
              Lock Now
            </button>
          )}
        </div>
      </div>

      {statusQuery.isError && (
        <Message kind="warn">
          Could not check the vault ({errorMessage(statusQuery.error)}). Nothing in it is shown until it answers.{" "}
          <button type="button" onClick={() => void askAgain()} className="underline">
            Try again
          </button>
        </Message>
      )}
      {notice && <Message kind="good">{notice}</Message>}
      {error && <Message kind="bad">{error}</Message>}
      {open && opens && opens.tried > 0 && (
        <Message kind={opens.opened === opens.tried ? "good" : "warn"}>
          This passphrase opens {opens.opened} of {opens.newest_only ? "the newest " : ""}
          {opens.tried} sealed file(s).
          {opens.opened < opens.tried &&
            " The rest did not open with it: they may have another passphrase or be damaged."}
        </Message>
      )}

      {!open && (
        <form onSubmit={unlock} className="mt-4 flex flex-wrap items-center gap-2">
          <input
            type="password"
            aria-label="Vault passphrase"
            value={passphrase}
            onChange={(e) => setPassphrase(e.target.value)}
            placeholder="Enter vault passphrase (min 8 chars)"
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-hidden"
          />
          <select
            aria-label="Auto-lock after"
            value={ttlSeconds}
            onChange={(e) => setTtlSeconds(Number(e.target.value))}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-sm text-slate-200"
          >
            <option value={300}>Auto-lock: 5 min</option>
            <option value={900}>Auto-lock: 15 min</option>
            <option value={1800}>Auto-lock: 30 min</option>
          </select>
          <button
            type="submit"
            disabled={passphrase.length < 8 || busy || !known}
            className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
          >
            Unlock Vault
          </button>
          <p className="w-full text-xs text-slate-400">
            When you choose a passphrase, a few unrelated words are safer than 8 characters and
            easier to remember. A forgotten passphrase cannot be recovered.
          </p>
          <p className="w-full text-xs text-slate-400">
            Sealing a file also removes its text from search and chat. Database copies made before
            that still hold it.
          </p>
        </form>
      )}

      {!sealing && (
        <div className="mt-4">
          <SwitchedOffNotice detail="Nothing new can be sealed. Sealed files can still be unlocked and opened." />
        </div>
      )}

      {open ? (
        <VaultContents
          sealing={sealing}
          askCandidates={modules.ready && sealing}
          protectedBytes={status?.protected_bytes}
          ageAvailable={!!status?.age_cli_available}
        />
      ) : (
        <>
          {known && status.readable_copies && (
            <Message kind="warn">
              Some sealed files still have a readable copy on this computer. Unlock the vault to see them.
            </Message>
          )}
          <p className="py-6 text-center text-xs text-slate-500">Unlock the vault to see what is in it.</p>
        </>
      )}
    </div>
  );
};

/** Everything that names a file. Shown only while the vault is unlocked: its messages and
 * half-made choices go with it when it locks. */
function VaultContents({
  sealing,
  askCandidates,
  protectedBytes,
  ageAvailable,
}: {
  sealing: boolean;
  askCandidates: boolean;
  protectedBytes: number | null | undefined;
  ageAvailable: boolean;
}) {
  const client = useQueryClient();
  const itemsQuery = useQuery({ queryKey: [...CONTENT, "items"], queryFn: () => api.vaultItems(), gcTime: 0 });
  const candidatesQuery = useQuery({
    queryKey: [...CONTENT, "candidates"],
    queryFn: () => api.vaultCandidates(),
    gcTime: 0,
    enabled: askCandidates,
  });
  const readablesQuery = useQuery({ queryKey: [...CONTENT, "readable"], queryFn: () => api.vaultReadableCopies(), gcTime: 0 });
  const [tab, setTab] = useState<"sealed" | "candidates">("sealed");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  // null until the server asks for the passphrase a second time (nothing sealed to check it by).
  const [again, setAgain] = useState<string | null>(null);

  const items = itemsQuery.data ?? [];
  const candidates = candidatesQuery.data ?? [];
  const readables = readablesQuery.data?.items ?? [];
  const queries = [itemsQuery, readablesQuery, ...(askCandidates ? [candidatesQuery] : [])];
  const failure = queries.find((q) => q.isError);
  // An action is offered only on lists that are known to be current.
  const off = busyId !== null || queries.some((q) => q.isRefetchError);
  // Invalidate, never refetch: an action that ends after the vault has locked must load nothing.
  const reload = () =>
    Promise.allSettled([
      client.invalidateQueries({ queryKey: CONTENT }),
      client.invalidateQueries({ queryKey: ANY_STATUS }),
      filesMoved(client), // sealing sets the original aside
    ]);

  const act = async (id: string, fn: () => Promise<{ good?: string; bad?: string }>) => {
    setBusyId(id);
    setError(null);
    setNotice(null);
    try {
      const said = await fn();
      setNotice(said.good ?? null);
      setError(said.bad ?? null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      await reload();
      setBusyId(null);
    }
  };

  const removeReadable = (id: string) => {
    if (confirmingId !== id) {
      setConfirmingId(id); // first click only asks; nothing is deleted yet
      return;
    }
    setConfirmingId(null);
    void act(id, async () => {
      const r = await api.vaultRemoveReadable(id);
      return { good: `Readable copy removed (${formatBytes(r.freed_bytes)} freed). The sealed copy is untouched.` };
    });
  };

  const tabClass = (name: typeof tab) =>
    `rounded-lg px-3 py-1.5 font-medium ${
      tab === name ? "bg-indigo-600 text-white" : "bg-slate-800 text-slate-300 hover:bg-slate-700"
    }`;

  return (
    <>
      {notice && <Message kind="good">{notice}</Message>}
      {error && <Message kind="bad">{error}</Message>}
      {failure && (
        <Message kind="warn">
          {failure.isRefetchError ? "Could not refresh" : "Could not load"} ({errorMessage(failure.error)}).
          {failure.isRefetchError && " What you see may be old."}{" "}
          <button type="button" onClick={() => void reload()} className="underline">
            Try again
          </button>
        </Message>
      )}

      {readables.length > 0 && (
        <div className={`mt-4 rounded-lg border px-3 py-2 text-xs ${BOX.warn}`}>
          <p className="font-medium">
            Readable copies of sealed files are still on disk (kept {readables[0].hold_days} days after sealing).
          </p>
          <ul className="mt-2 space-y-1.5">
            {readables.map((r) => (
              <li key={r.vault_item_id} className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 truncate">
                  <PathText value={r.filename} /> ({formatBytes(r.size_bytes)})
                </span>
                {r.ready ? (
                  <button
                    type="button"
                    onClick={() => removeReadable(r.vault_item_id)}
                    disabled={off}
                    className={`rounded-lg px-2.5 py-1 font-medium disabled:opacity-40 ${
                      confirmingId === r.vault_item_id
                        ? "bg-rose-600 text-white hover:bg-rose-500"
                        : "bg-slate-800 text-slate-200 hover:bg-slate-700"
                    }`}
                  >
                    {confirmingId === r.vault_item_id ? "Click again to remove it for good" : "Remove the readable copy now"}
                  </button>
                ) : (
                  <span className="text-slate-400">{r.days_left} day(s) left</span>
                )}
                {r.note && <span className="w-full text-slate-400">{r.note}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {items.length > 0 && <SealedBackupCopies queryKey={[...CONTENT, "backup-copies"]} />}

      <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-2 text-xs">
          <button type="button" onClick={() => setTab("sealed")} className={tabClass("sealed")}>
            Sealed Vault{itemsQuery.data ? ` (${items.length})` : ""}
          </button>
          {sealing && (
            <button type="button" onClick={() => setTab("candidates")} className={tabClass("candidates")}>
              Sensitive Candidates{candidatesQuery.data ? ` (${candidates.length})` : ""}
            </button>
          )}
        </div>
        <span className="text-xs text-slate-400">
          {protectedBytes != null && `Protected: ${formatBytes(protectedBytes)}`}
          {ageAvailable ? " • age CLI detected" : ""}
        </span>
      </div>

      {tab === "sealed" || !sealing ? (
        <div className="mt-3 space-y-2">
          {!itemsQuery.data ? (
            <p className="py-6 text-center text-xs text-slate-500">{itemsQuery.isError ? "Not loaded." : "Loading…"}</p>
          ) : items.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-500">
              {sealing
                ? "No files sealed yet. Switch to Sensitive Candidates to protect local-only personal files."
                : "No files are sealed."}
            </p>
          ) : (
            items.map((item) => (
              <div
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium text-slate-100"><PathText value={item.original_filename} /></div>
                  <div className="truncate text-slate-400">
                    {formatBytes(item.original_size_bytes)} • {item.backend} • {item.status}
                  </div>
                </div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      act(item.id, async () => {
                        const r = await api.vaultVerify(item.id);
                        return r.verified
                          ? { good: "Ciphertext SHA-256 verified intact on disk." }
                          : { bad: r.reason ?? "The sealed file has changed since it was made." };
                      })
                    }
                    disabled={off}
                    className="rounded-md bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700 disabled:opacity-50"
                  >
                    Verify
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      act(item.id, async () => {
                        const r = await api.vaultUnseal(item.id);
                        return { good: `Checked and restored to: ${r.restored_path}` };
                      })
                    }
                    disabled={off}
                    className="rounded-md bg-emerald-700 px-2.5 py-1 text-white hover:bg-emerald-600 disabled:opacity-40"
                  >
                    Restore
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      ) : (
        <div className="mt-3 space-y-2">
          {again !== null && (
            <input
              type="password"
              aria-label="Vault passphrase again"
              value={again}
              onChange={(e) => setAgain(e.target.value)}
              placeholder="Type the passphrase again, then press Seal to Vault"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-hidden"
            />
          )}
          {!candidatesQuery.data ? (
            <p className="py-6 text-center text-xs text-slate-500">{candidatesQuery.isError ? "Not loaded." : "Loading…"}</p>
          ) : candidates.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-500">All sensitive and local-only files are already protected.</p>
          ) : (
            candidates.map((cand) => (
              <div
                key={cand.asset_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium text-slate-100"><PathText value={cand.filename} /></div>
                  <div className="truncate text-slate-400">
                    {cand.root_label} • {formatBytes(cand.size_bytes)}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() =>
                    act(cand.asset_id, async () => {
                      try {
                        await api.vaultSeal(cand.asset_id, again || undefined);
                      } catch (err) {
                        // Ask for it (again) when there is none, or the two differed.
                        if (again !== null || (err instanceof ApiError && err.status === 428)) setAgain("");
                        throw err;
                      }
                      setAgain(null);
                      return { good: "File encrypted into .solid_vault/ and original safely quarantined." };
                    })
                  }
                  disabled={off}
                  className="rounded-md bg-indigo-600 px-3 py-1 font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
                >
                  {busyId === cand.asset_id ? "Sealing..." : "Seal to Vault"}
                </button>
              </div>
            ))
          )}
        </div>
      )}
    </>
  );
}

export default PersonalVaultPanel;
