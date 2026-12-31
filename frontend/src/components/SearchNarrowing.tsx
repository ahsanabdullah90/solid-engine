import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bookmark, SlidersHorizontal, Trash2 } from "lucide-react";

import { api, Category, errorMessage, Project, SavedSearch, SearchFilters } from "../api/client";

/** File name endings by the name a person knows them by. */
const KINDS: Record<string, string[]> = {
  PDF: [".pdf"],
  "Word documents": [".doc", ".docx", ".odt", ".rtf"],
  Spreadsheets: [".csv", ".ods", ".xls", ".xlsx"],
  Presentations: [".odp", ".ppt", ".pptx"],
  Pictures: [".bmp", ".gif", ".heic", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"],
  "Text and notes": [".md", ".txt"],
  Email: [".eml", ".msg"],
};
const MB = 1024 * 1024;
const same = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x));

const FIELD = "rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 text-xs text-white";

/** The filters of the Search screen and the searches kept with them. */
export default function SearchNarrowing({
  query,
  filters,
  onFilters,
  onRun,
  projects,
  categories,
  busy,
}: {
  query: string;
  filters: SearchFilters;
  onFilters: (filters: SearchFilters) => void;
  onRun: (saved: SavedSearch) => void;
  projects?: Project[];
  categories?: Category[];
  busy: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState<string | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const saved = useQuery({ queryKey: ["searches"], queryFn: api.listSavedSearches, gcTime: 0 });
  const roots = useQuery({ queryKey: ["hub", "roots"], queryFn: api.listRoots, enabled: open, gcTime: 0 });

  const count = Object.values(filters).filter((v) => v !== undefined && v !== null).length;
  // An empty choice takes the filter away: nothing empty is ever sent.
  const set = (key: keyof SearchFilters, value: unknown) => {
    const next: Record<string, unknown> = { ...filters };
    if (value === "" || value === undefined || value === null) delete next[key];
    else next[key] = value;
    onFilters(next as SearchFilters);
  };
  // A kept search may name something since removed: it still narrows, so the box has to say so.
  const gone = (id: string | null | undefined, list: { id: string }[] | undefined, what: string) =>
    id && list && !list.some((x) => x.id === id) ? <option value={id}>A {what} that is no longer here</option> : null;
  const size = (key: "min_bytes" | "max_bytes", text: string) =>
    set(key, text === "" || Number(text) < 0 ? undefined : Math.round(Number(text) * MB));
  const kindName = filters.kind ? (Object.keys(KINDS).find((k) => same(KINDS[k], filters.kind!)) ?? "other") : "";

  const act = async (run: () => Promise<unknown>) => {
    setRefused(null);
    try {
      await run();
      await queryClient.invalidateQueries({ queryKey: ["searches"] });
      return true;
    } catch (err) {
      setRefused(errorMessage(err));
      return false;
    }
  };

  return (
    <div className="space-y-2 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/4 px-2.5 py-1 text-slate-200 hover:bg-white/8"
        >
          <SlidersHorizontal className="h-3 w-3" /> Filters{count ? ` (${count})` : ""}
        </button>
        {count > 0 && (
          <button type="button" onClick={() => onFilters({})} className="text-slate-400 underline hover:text-white">
            Remove filters
          </button>
        )}
        {name === null ? (
          <button
            type="button"
            disabled={!query.trim()}
            onClick={() => setName(query.trim().slice(0, 120))}
            className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/4 px-2.5 py-1 text-slate-200 hover:bg-white/8 disabled:opacity-40"
          >
            <Bookmark className="h-3 w-3" /> Save this search
          </button>
        ) : (
          <form
            className="flex gap-1"
            onSubmit={async (e) => {
              e.preventDefault();
              if (!name.trim() || !query.trim()) return;
              if (await act(() => api.saveSearch(name.trim(), query.trim(), filters))) setName(null);
            }}
          >
            <input
              autoFocus
              aria-label="Name of the saved search"
              maxLength={120}
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setName(null)}
              className={FIELD}
            />
            <button className="rounded-lg bg-indigo-600 px-2.5 text-white hover:bg-indigo-500">Save</button>
          </form>
        )}
        {saved.data?.map((s) => (
          <span key={s.id} className="inline-flex items-center rounded-lg border border-indigo-400/30 bg-indigo-500/10">
            <button
              type="button"
              disabled={busy}
              onClick={() => onRun(s)}
              dir="auto"
              className="px-2.5 py-1 text-indigo-200 disabled:opacity-40"
            >
              {s.name}
            </button>
            <button
              type="button"
              aria-label={`Delete saved search ${s.name}`}
              disabled={busy}
              onClick={() => {
                if (window.confirm(`Delete the saved search "${s.name}"? No file is touched.`)) {
                  void act(() => api.deleteSavedSearch(s.id));
                }
              }}
              className="border-l border-white/10 px-1.5 py-1 text-slate-500 hover:text-rose-300"
            >
              <Trash2 className="h-3 w-3" />
            </button>
          </span>
        ))}
        {saved.isError && <span className="text-amber-300">Saved searches could not be loaded.</span>}
      </div>
      {refused && (
        <p role="alert" className="text-rose-300">
          {refused}
        </p>
      )}
      {open && (
        <div className="surface-card grid grid-cols-1 gap-2 rounded-2xl p-3 sm:grid-cols-4">
          <label className="grid gap-1 text-slate-400">
            Project
            <select className={FIELD} value={filters.project_id ?? ""} onChange={(e) => set("project_id", e.target.value)}>
              <option value="">Any project</option>
              {gone(filters.project_id, projects, "project")}
              {(projects ?? []).map((p) => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
          </label>
          <label className="grid gap-1 text-slate-400">
            Category
            <select className={FIELD} value={filters.category_id ?? ""} onChange={(e) => set("category_id", e.target.value)}>
              <option value="">Any category</option>
              {gone(filters.category_id, categories, "category")}
              {(categories ?? []).map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          </label>
          <label className="grid gap-1 text-slate-400">
            Watched folder
            <select className={FIELD} value={filters.folder_id ?? ""} onChange={(e) => set("folder_id", e.target.value)}>
              <option value="">Any folder</option>
              {gone(filters.folder_id, roots.data, "folder")}
              {(roots.data ?? []).map((r) => (
                <option key={r.id} value={r.id}>{r.name}</option>
              ))}
            </select>
          </label>
          <label className="grid gap-1 text-slate-400">
            Type of file
            <select
              className={FIELD}
              value={kindName}
              onChange={(e) => set("kind", KINDS[e.target.value])}
            >
              <option value="">Any type</option>
              {Object.keys(KINDS).map((k) => (
                <option key={k} value={k}>{k}</option>
              ))}
              {kindName === "other" && <option value="other">{filters.kind!.join(", ")}</option>}
            </select>
          </label>
          <label className="grid gap-1 text-slate-400">
            Changed from
            <input type="date" max="2999-12-30" className={FIELD} value={filters.changed_from ?? ""} onChange={(e) => set("changed_from", e.target.value)} />
          </label>
          <label className="grid gap-1 text-slate-400">
            Changed to
            <input type="date" max="2999-12-30" className={FIELD} value={filters.changed_to ?? ""} onChange={(e) => set("changed_to", e.target.value)} />
          </label>
          <label className="grid gap-1 text-slate-400">
            At least (MB)
            <input
              type="number"
              min="0"
              step="any"
              className={FIELD}
              value={filters.min_bytes != null ? +(filters.min_bytes / MB).toFixed(3) : ""}
              onChange={(e) => size("min_bytes", e.target.value)}
            />
          </label>
          <label className="grid gap-1 text-slate-400">
            At most (MB)
            <input
              type="number"
              min="0"
              step="any"
              className={FIELD}
              value={filters.max_bytes != null ? +(filters.max_bytes / MB).toFixed(3) : ""}
              onChange={(e) => size("max_bytes", e.target.value)}
            />
          </label>
        </div>
      )}
    </div>
  );
}
