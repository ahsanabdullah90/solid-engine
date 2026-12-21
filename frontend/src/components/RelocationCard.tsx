import { useEffect, useState } from "react";

import { api, errorMessage } from "../api/client";

interface Relocation {
  root_id: string;
  name: string;
  old_path: string;
  candidates: string[];
}

/** Asks before re-pointing a watched folder whose drive letter changed. Nothing changes until the owner clicks. */
export default function RelocationCard() {
  const [items, setItems] = useState<Relocation[]>([]);
  const [notice, setNotice] = useState<string | null>(null);

  const load = () =>
    api
      .rootRelocations()
      .then(setItems)
      .catch(() => setItems([]));

  useEffect(() => {
    load();
  }, []);

  const relocate = async (item: Relocation, newPath: string) => {
    try {
      const res = await api.relocateRoot(item.root_id, newPath);
      setNotice(`${item.name} now points to ${res.new_path} (${res.files_updated} files updated).`);
      await load();
    } catch (e) {
      setNotice(errorMessage(e));
    }
  };

  if (items.length === 0 && !notice) return null;

  return (
    <div className="surface-card rounded-2xl border border-amber-400/30 p-4">
      {items.map((item) => (
        <div key={item.root_id} className="mb-3">
          <p className="text-sm text-white">
            Your folder <strong>{item.name}</strong> is no longer at {item.old_path}.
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
                onClick={() => relocate(item, path)}
                className="mt-2 mr-2 rounded-lg border border-amber-400/40 px-3 py-1.5 text-xs text-amber-200 hover:bg-amber-500/15"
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
