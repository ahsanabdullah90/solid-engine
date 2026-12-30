import { useEffect, useRef, useState } from "react";
import PathText from "./PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { api, errorMessage, type NewComputerListing, type NewComputerStatus } from "../api/client";
import { askAgain, rootsQuery } from "../api/queries";

const statusQuery = { queryKey: ["system", "new-computer"], queryFn: () => api.newComputer(), gcTime: 0 };
const button =
  "rounded-lg border border-white/10 bg-white/4 px-3 py-1.5 text-xs text-slate-200 hover:bg-white/8 disabled:opacity-50";

type Copy = NewComputerListing["backups"][number]["copies"][number];

const when = (iso: string) => new Date(iso).toLocaleString();
/** Plain copies and the ones the key showed, each name once, newest first. */
function merged(plain: Copy[], opened: Copy[] = []): Copy[] {
  const byName = new Map([...opened, ...plain].map((copy) => [copy.name, copy]));
  return [...byName.values()].sort((a, b) => Date.parse(b.made) - Date.parse(a.made));
}
const many = (n: number, one: string, more: string) => `${n} ${n === 1 ? one : more}`;

function confirmText(copy: Copy, status: NewComputerStatus): string {
  const made = [
    status.projects && many(status.projects, "project", "projects"),
    status.categories && many(status.categories, "category of your own", "categories of your own"),
    status.rules && many(status.rules, "rule", "rules"),
  ].filter(Boolean);
  return [
    `Load the copy made ${when(copy.made)}?`,
    "This computer's own empty list is set aside, not deleted.",
    // Take this line out when folders can be found again (new-PC PR 3).
    "In this version your folders cannot be connected on this computer yet. You will see the list, but no new files from those folders.",
    made.length ? `Set aside with it, made on this computer: ${made.join(", ")}.` : "",
    "Loading can take several minutes. The app restarts itself and this page comes back by itself.",
  ]
    .filter(Boolean)
    .join("\n\n");
}

/** Use another computer's backup on an empty installation, and what to do after it. */
export default function NewComputerCard() {
  const client = useQueryClient();
  const status = useQuery({
    ...statusQuery,
    refetchInterval: (query) => (query.state.data?.loading ? 3000 : false),
  }).data;
  const roots = useQuery(rootsQuery).data ?? [];
  const [listing, setListing] = useState<NewComputerListing | null>(null);
  const [opened, setOpened] = useState<Record<string, Copy[]>>({});
  const [keys, setKeys] = useState<Record<string, string>>({});
  const [shown, setShown] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  // The app is back after loading: everything else on the page is from before.
  const wasLoading = useRef(false);
  useEffect(() => {
    if (wasLoading.current && !status?.loading) void askAgain(client);
    wasLoading.current = !!status?.loading;
  }, [status?.loading, client]);

  const run = async (label: string, action: () => Promise<void>) => {
    setBusy(label);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(errorMessage(e));
    }
    setBusy(null);
  };

  const again = () => client.invalidateQueries({ queryKey: statusQuery.queryKey });

  const choose = () =>
    run("Waiting for the folder window…", async () => {
      const found = await api.newComputerPlace();
      if (found.place === null) return;
      setListing(found);
      setOpened({});
      setKeys({});
    });

  const open = (folder: string) =>
    run("Opening the backup…", async () => {
      const found = await api.newComputerOpen(folder, keys[folder] ?? "");
      setKeys({ ...keys, [folder]: "" });
      setShown({ ...shown, [folder]: false });
      setOpened({ ...opened, [folder]: found.copies });
    });

  const load = (folder: string, copy: Copy) => {
    if (!status || !window.confirm(confirmText(copy, status))) return;
    void run("Getting the copy ready…", async () => {
      await api.newComputerLoad(folder, copy.name);
      setListing(null);
      client.setQueryData(statusQuery.queryKey, { ...status, loading: true, result: null });
    });
  };

  const removeCopy = () => {
    if (!window.confirm("Remove the copy fetched from the backup? The original stays in the backup.")) return;
    void run("Removing the copy…", async () => {
      await api.newComputerRemoveCopy();
      await again();
    });
  };

  const dismiss = () =>
    run("Closing…", async () => {
      await api.newComputerDismiss();
      await again();
    });

  if (!status) return null;
  const { loading, result } = status;
  if (!loading && !result && !status.fetched_copy && !status.empty) return null;

  return (
    <div className="surface-card space-y-3 rounded-2xl p-5 text-xs text-slate-300">
      {error && (
        <p role="alert" className="text-rose-200">
          {error}
        </p>
      )}
      {busy && <p className="text-indigo-200">{busy}</p>}

      {loading && (
        <p role="status" className="text-sm text-indigo-200">
          Loading the backup. This can take several minutes. Leave this page open: it comes back by itself.
        </p>
      )}

      {result && result.state !== "loaded" && (
        <>
          <p className="text-amber-200">{result.message}</p>
          <button type="button" className={button} onClick={() => void dismiss()}>
            OK
          </button>
        </>
      )}

      {result?.state === "loaded" && (
        <>
          <h2 className="font-display text-base font-bold text-white">The backup is loaded. What to do now</h2>
          <p>
            All folders are paused and private. Nothing is scanned until a folder is found again on this computer.
          </p>
          {roots.map((root) => (
            <div key={root.id} className="flex flex-wrap items-center gap-2">
              <strong className="text-white">{root.name}</strong>
              <PathText value={root.root_path} />
              <button type="button" className={button} disabled>
                Find this folder
              </button>
              <span className="text-slate-500">Comes in a later version.</span>
            </div>
          ))}
          <ul className="list-disc space-y-1 pl-5">
            <li>Type your API keys and cloud logins again.</li>
            <li>Choose a backup place on the Backups page. A new recovery key is shown then.</li>
            <li>Your rules and backup schedules are off. Switch them on after your folders are found: rules point to folders of the other computer.</li>
          </ul>
        </>
      )}

      {!loading && status.fetched_copy && (
        <button type="button" className={button} disabled={!!busy} onClick={removeCopy}>
          Remove the copy fetched from the backup
        </button>
      )}

      {result?.state === "loaded" && (
        <button type="button" className={`${button} block`} onClick={() => void dismiss()}>
          Close this list
        </button>
      )}

      {!loading && status.empty && result?.state !== "loaded" && (
        <>
          <p>Moving from another computer? Load the list of your files from its backup.</p>
          <button type="button" className={button} disabled={!!busy} onClick={() => void choose()}>
            Use a backup from another computer
          </button>
        </>
      )}

      {!loading && status.empty && listing && (
        <div className="space-y-3">
          <p>
            Backups in <PathText value={listing.place ?? ""} />
          </p>
          {listing.unreadable > 0 && (
            <p className="text-amber-200">
              {many(listing.unreadable, "folder", "folders")} could not be read there.
            </p>
          )}
          {listing.backups.length === 0 && (
            <p>No backup of this app was found there. Choose the folder the other computer backed up to.</p>
          )}
          {listing.backups.map((backup) => {
            const copies = merged(backup.copies, opened[backup.folder]);
            const computer = backup.computer || "another computer";
            return (
              <div key={backup.folder} className="space-y-2 rounded-xl border border-white/10 p-3">
                <p className="text-white">Backup of {computer}</p>
                {backup.encrypted && !opened[backup.folder] && (
                  <form
                    className="flex flex-wrap items-center gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void open(backup.folder);
                    }}
                  >
                    <input
                      type={shown[backup.folder] ? "text" : "password"}
                      spellCheck={false}
                      autoComplete="off"
                      aria-label={`Recovery key for ${computer}`}
                      placeholder="Recovery key"
                      value={keys[backup.folder] ?? ""}
                      onChange={(e) => setKeys({ ...keys, [backup.folder]: e.target.value })}
                      className="w-72 rounded-lg border border-white/10 bg-black/30 px-3 py-1.5 text-slate-200"
                    />
                    <label className="flex items-center gap-1">
                      <input
                        type="checkbox"
                        checked={!!shown[backup.folder]}
                        onChange={(e) => setShown({ ...shown, [backup.folder]: e.target.checked })}
                      />
                      Show
                    </label>
                    <button type="submit" className={button} disabled={!!busy || !keys[backup.folder]}>
                      Open the encrypted backup
                    </button>
                    <span className="text-slate-500">The other computer showed you this key when its backup was set up.</span>
                  </form>
                )}
                {opened[backup.folder]?.length === 0 && (
                  <p className="text-amber-200">This backup opens, but holds no copy of the file list.</p>
                )}
                {copies.map((copy) => (
                  <div key={copy.name} className="flex flex-wrap items-center gap-2">
                    <span>Copy made {when(copy.made)}</span>
                    <button type="button" className={button} disabled={!!busy} onClick={() => load(backup.folder, copy)}>
                      Load this copy
                    </button>
                  </div>
                ))}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
