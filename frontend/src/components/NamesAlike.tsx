import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, SimilarPair } from "../api/client";

/** Projects and categories whose names look alike. It reports only, and shows nothing without a pair. */
export default function NamesAlike({ group }: { group: string }) {
  const query = useQuery({ queryKey: [group, "names"], queryFn: api.similarNames, gcTime: 0 });
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const pairs = query.data?.pairs ?? [];
  if (!pairs.length) return null;

  const different = async (pair: SimilarPair) => {
    setBusy(true);
    setNotice(null);
    try {
      await api.namesAreDifferent(pair.a.id, pair.b.id);
      await query.refetch();
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const side = ({ name, path, files }: SimilarPair["a"]) => (
    <div className="min-w-0">
      <span className="font-medium text-white">{name}</span>
      <span className="text-slate-400">
        {" "}
        ({files} {files === 1 ? "file" : "files"})
      </span>
      {path && path !== name && <div className="truncate text-slate-400">{path}</div>}
    </div>
  );

  return (
    <div className="surface-card rounded-2xl p-5 text-xs">
      <h2 className="mb-1 font-display text-sm font-bold text-white">Names that look alike</h2>
      <p className="mb-3 text-slate-400">Nothing is merged or renamed.</p>
      <ul className="space-y-2">
        {pairs.map((pair) => (
          <li key={`${pair.a.id}${pair.b.id}`} className="surface-inset flex items-center gap-3 rounded-lg px-3 py-2">
            <span className="shrink-0 text-slate-400">{pair.kind === "project" ? "Projects" : "Categories"}</span>
            <div className="grid min-w-0 flex-1 gap-2 sm:grid-cols-2">
              {side(pair.a)}
              {side(pair.b)}
            </div>
            <button
              type="button"
              disabled={busy}
              onClick={() => void different(pair)}
              className="shrink-0 rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-slate-200 hover:bg-white/8 disabled:opacity-50"
            >
              These are different
            </button>
          </li>
        ))}
      </ul>
      {query.data!.more > 0 && <p className="mt-2 text-slate-400">And {query.data!.more} more {query.data!.more === 1 ? "pair" : "pairs"}.</p>}
      {notice && <p className="mt-2 text-amber-300">{notice}</p>}
    </div>
  );
}
