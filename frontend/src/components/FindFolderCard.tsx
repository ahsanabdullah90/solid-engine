import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { api, errorMessage, type FolderMatch, type FolderToFind } from "../api/client";
import { askAgain } from "../api/queries";
import FolderPathInput from "./FolderPathInput";
import PathText from "./PathText";

/** Folders that came from another computer. Looking compares only; nothing changes until the yes. */
export default function FindFolderCard() {
  const list = useQuery({ queryKey: ["system", "folders-to-find"], queryFn: () => api.foldersToFind(), gcTime: 0 });
  const items = list.data ?? [];

  if (items.length === 0) return null;

  return (
    <div className="surface-card rounded-2xl border border-amber-400/30 p-4">
      <p className="text-sm font-semibold text-white">Find your folders on this computer</p>
      <p className="mb-3 text-xs text-slate-400">
        Copy each folder here, then pick it. Until then it is not scanned and nothing in it is marked missing.
      </p>
      {items.map((item) => (
        <Row key={item.root_id} item={item} />
      ))}
    </div>
  );
}

function Row({ item }: { item: FolderToFind }) {
  const client = useQueryClient();
  const [path, setPath] = useState("");
  const [match, setMatch] = useState<FolderMatch | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (task: () => Promise<void>) => {
    setBusy(true);
    setNotice(null);
    try {
      await task();
    } catch (e) {
      setNotice(errorMessage(e));
    }
    setBusy(false);
  };

  return (
    <div className="mb-3">
      <p className="text-sm text-white">
        <strong>{item.name}</strong> was at <PathText value={item.old_path} />
      </p>
      <FolderPathInput
        id={`find-${item.root_id}`}
        label={`Where ${item.name} is now`}
        value={path}
        onChange={(value) => {
          setPath(value);
          setMatch(null);
        }}
        placeholder="The folder on this computer"
      />
      <button
        type="button"
        disabled={busy || !path.trim()}
        onClick={() => run(async () => setMatch(await api.lookForFolder(item.root_id, path)))}
        className="mt-2 rounded-lg border border-white/10 px-3 py-1.5 text-xs text-slate-200 hover:bg-white/8 disabled:opacity-50"
      >
        {busy ? "Comparing…" : "Compare"}
      </button>
      {match && (
        <div className="mt-2 text-xs text-slate-300">
          <p>
            {match.matched} files match, {match.changed} changed, {match.missing} not there, {match.new} new.
            {match.online > 0 && ` ${match.online} only online, not checked.`}
          </p>
          <p className="text-slate-400">
            {match.checked} of them compared by content, the others by name and size. The first scan checks the rest.
          </p>
          {match.other_marker && (
            <p className="text-amber-200">
              Another computer or another watched folder has marked this folder. If another computer still watches it
              (a shared or carried drive), it will stop scanning it after your yes.
            </p>
          )}
          {match.enough ? (
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                run(async () => {
                  const { enough: _, ...seen } = match;
                  await api.takeUpFolder(item.root_id, seen);
                  await askAgain(client);
                })
              }
              className="mt-1 rounded-lg border border-amber-400/40 px-3 py-1.5 text-xs text-amber-200 hover:bg-amber-500/15 disabled:opacity-50"
            >
              Yes, this is the folder
            </button>
          ) : (
            <p className="text-amber-200">
              {match.matched + match.changed + match.missing === 0
                ? "There is no file here to compare by, so this cannot be taken up."
                : "Fewer than half match, so this does not look like the folder."}
            </p>
          )}
        </div>
      )}
      {notice && <p className="mt-1 text-xs text-rose-300">{notice}</p>}
    </div>
  );
}
