import React, { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, formatBytes, type VaultBackupCopy } from "../api/client";
import PathText from "./PathText";

const WHERE: Record<string, string> = {
  old_place: "at the file's old place",
  set_aside: "the original set aside when it was sealed",
  earlier: "an earlier version the backup kept",
};

/** Readable copies of sealed files that a plain folder backup still holds. Listed on request,
 * deleted only on a second click. Rendered only while the vault is unlocked. */
export function SealedBackupCopies({ queryKey }: { queryKey: readonly string[] }) {
  const client = useQueryClient();
  const [asked, setAsked] = useState(false);
  // Only what the owner changed; by default the copies with the sealed content are ticked.
  const [changed, setChanged] = useState<Record<string, boolean>>({});
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const query = useQuery({ queryKey, queryFn: () => api.vaultBackupCopies(), gcTime: 0, enabled: asked });
  const files = query.data?.files ?? [];
  const key = (item: string, copy: VaultBackupCopy) => `${item}|${copy.at}`;
  const ticked = (item: string, copy: VaultBackupCopy) => changed[key(item, copy)] ?? copy.same_content;
  const chosen = files.flatMap((file) =>
    file.copies
      .filter((copy) => ticked(file.vault_item_id, copy))
      .map((copy) => ({ vault_item_id: file.vault_item_id, at: copy.at, sha256: copy.sha256 }))
  );
  // Ticked copies the sealed file does not hold: deleting one may lose that version.
  const only = files
    .flatMap((file) => file.copies.filter((copy) => !copy.same_content && ticked(file.vault_item_id, copy)))
    .length;

  const look = () => {
    setDone(null);
    setProblems([]);
    if (asked) void client.invalidateQueries({ queryKey });
    else setAsked(true);
  };

  const remove = async () => {
    if (!confirming) {
      setConfirming(true); // first click only asks
      return;
    }
    setConfirming(false);
    setBusy(true);
    setDone(null);
    setProblems([]);
    try {
      const said = await api.vaultRemoveBackupCopies(chosen);
      const noun = said.removed === 1 ? "copy" : "copies";
      setDone(`${said.removed} ${noun} deleted from the backup (${formatBytes(said.freed_bytes)} freed).`);
      setProblems(said.kept.map((k) => `${k.filename}: ${k.reason}`));
    } catch (err) {
      setProblems([errorMessage(err)]);
    } finally {
      setChanged({});
      await client.invalidateQueries({ queryKey });
      setBusy(false);
    }
  };

  return (
    <div className="mt-4 rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-300">
      <p className="font-medium">Readable copies of sealed files in your backup</p>
      <p className="mt-1 text-slate-400">
        A backup made before a file was sealed can still hold it as a readable file. New backups take only the sealed
        copy.
      </p>
      <button
        type="button"
        onClick={look}
        disabled={busy || query.isFetching}
        className="mt-2 rounded-lg bg-slate-800 px-2.5 py-1 font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40"
      >
        {query.isFetching ? "Looking..." : "Look for readable copies"}
      </button>
      {done && (
        <p role="status" className="mt-2 text-emerald-300">
          {done}
        </p>
      )}
      {problems.map((problem) => (
        <p role="alert" key={problem} className="mt-2 text-amber-200">
          {problem}
        </p>
      ))}
      {asked && query.isError && (
        <p role="alert" className="mt-2 text-amber-200">
          Could not look ({errorMessage(query.error)}).
        </p>
      )}
      {query.data?.problem && (
        <p role="alert" className="mt-2 text-amber-200">
          {query.data.problem}
        </p>
      )}
      {query.data && !query.data.problem && files.length === 0 && (
        <p className="mt-2">Nothing to delete was found in the folders looked at.</p>
      )}
      {query.data && !query.data.problem && (
        <div className="mt-2 text-slate-400">
          {query.data.left_out.map((line) => (
            <p key={line} className="text-amber-200">
              {line}
            </p>
          ))}
          <p>
            Only the folders backed up now, in this app's own folder at the chosen place, are looked at. Older copies
            elsewhere and encrypted backups are not listed.
          </p>
        </div>
      )}
      {files.length > 0 && (
        <>
          <ul className="mt-2 space-y-2">
            {files.map((file) => (
              <li key={file.vault_item_id}>
                <p className="font-medium">
                  <PathText value={file.filename} />
                </p>
                {file.copies.map((copy) => (
                  <label key={copy.at} className="mt-1 flex items-start gap-2">
                    <input
                      type="checkbox"
                      checked={ticked(file.vault_item_id, copy)}
                      onChange={(e) => {
                        setConfirming(false);
                        setChanged({ ...changed, [key(file.vault_item_id, copy)]: e.target.checked });
                      }}
                    />
                    <span className="min-w-0 break-all">
                      {WHERE[copy.kind] ?? copy.kind}
                      {!copy.same_content && ", other content"}: <PathText value={copy.at} /> (
                      {formatBytes(copy.size_bytes)})
                      {!copy.same_content && (
                        <span className="block text-amber-200">
                          The sealed file does not hold this. It may be the only copy of that version.
                        </span>
                      )}
                    </span>
                  </label>
                ))}
                {file.also_under.length > 0 && (
                  <p className="mt-1 text-slate-400">
                    The same content is also kept under other names, which are left alone: {file.also_under.join(", ")}.
                  </p>
                )}
              </li>
            ))}
          </ul>
          <p className="mt-2 text-slate-400">
            This deletes for good, from the backup only. A file goes only if its sealed copy opens and is in the backup
            too. Older database copies may still hold its text until newer ones replace them (up to 14 are kept).
            Encrypted (restic) backups keep their earlier versions, which cannot be read without the recovery key. A
            deleted file may be recoverable with special tools, for example from a USB stick.
          </p>
          {confirming && only > 0 && (
            <p role="alert" className="mt-2 text-rose-300">
              {only} of these {only === 1 ? "holds" : "hold"} other content than the sealed file and may be the only copy
              of that version.
            </p>
          )}
          <button
            type="button"
            onClick={() => void remove()}
            disabled={busy || query.isRefetchError || chosen.length === 0}
            className={`mt-2 rounded-lg px-2.5 py-1 font-medium disabled:opacity-40 ${
              confirming ? "bg-rose-600 text-white hover:bg-rose-500" : "bg-slate-800 text-slate-200 hover:bg-slate-700"
            }`}
          >
            {confirming
              ? `Click again to delete ${chosen.length} for good`
              : `Delete ${chosen.length} from the backup`}
          </button>
        </>
      )}
    </div>
  );
}
