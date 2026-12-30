import { useState } from "react";
import PathText from "./PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { api, errorMessage, type Relocation } from "../api/client";
import { askAgain } from "../api/queries";

/** Asks before re-pointing a watched folder whose drive letter changed. Nothing changes until the owner clicks. */
export default function RelocationCard() {
  const client = useQueryClient();
  const list = useQuery({ queryKey: ["system", "relocations"], queryFn: () => api.rootRelocations(), gcTime: 0 });
  const items = list.data ?? [];
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const relocate = async (item: Relocation, newPath: string) => {
    setBusy(true);
    try {
      const res = await api.relocateRoot(item.root_id, newPath);
      setNotice(`${item.name} now points to ${res.new_path} (${res.files_updated} files updated).`);
    } catch (e) {
      setNotice(errorMessage(e));
    }
    await askAgain(client);
    setBusy(false);
  };

  if (items.length === 0 && !notice) return null;

  return (
    <div className="surface-card rounded-2xl border border-amber-400/30 p-4">
      {items.map((item) => (
        <div key={item.root_id} className="mb-3">
          <p className="text-sm text-white">
            Your folder <strong>{item.name}</strong> is no longer at <PathText value={item.old_path} />.
          </p>
          {item.candidates.length === 0 ? (
            <p className="text-xs text-slate-400">
              It was not found on another drive. Nothing has been changed.
            </p>
          ) : (
            item.candidates.map((path) => (
              <button
                key={path}
                type="button"
                disabled={busy || list.isRefetchError}
                onClick={() => relocate(item, path)}
                className="mt-2 mr-2 rounded-lg border border-amber-400/40 px-3 py-1.5 text-xs text-amber-200 hover:bg-amber-500/15 disabled:opacity-50"
              >
                Update to {path}
              </button>
            ))
          )}
        </div>
      ))}
      {notice && <p className="text-xs text-slate-300">{notice}</p>}
    </div>
  );
}
