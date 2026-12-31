import React, { useEffect, useMemo, useRef, useState } from "react";
import PathText from "../components/PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderKanban, Plus, Search, ShieldAlert, Sparkles, X } from "lucide-react";
import { api, Asset, AssetLink, errorMessage, formatBytes, SearchFilters, SearchHit } from "../api/client";
import ProjectTimelinePanel from "../components/ProjectTimelinePanel";
import NamesAlike from "../components/NamesAlike";
import ProjectNaming from "../components/ProjectNaming";
import SearchNarrowing from "../components/SearchNarrowing";
import SearchResult from "../components/SearchResult";
import { CloudRelease } from "../components/CloudRelease";
import SwitchedOffNotice from "../components/SwitchedOffNotice";
import { useModules } from "../components/useModules";

/** Every query for this screen starts with the "hub" group (api/liveEvents.ts). */
const GROUP = ["hub"] as const;

/** Why a file was not indexed, by the reason the answer names. */
const NOT_INDEXED: Record<string, string> = {
  gpu_queue_paused: "Not indexed yet: the local queue is paused. Resume it, then try again.",
  module_state_unreadable: "Not indexed yet: the app could not read which modules are on. Try again.",
  asset_missing: "Not indexed: the file is no longer there.",
};
/** How sorting ended, by its final status. */
const SORTED: Record<string, string> = {
  LINKED: "Asset indexed and classified.",
  AWAITING_APPROVAL: "Asset indexed. A suggestion waits for your OK in the Inbox.",
  INBOX: "Asset indexed. No sure match, so it waits in the Inbox.",
  MISSING_ASSET: "Asset indexed, but not sorted: the file is no longer there.",
};

export default function HubPage({ asked }: { asked?: { query: string } | null } = {}) {
  const queryClient = useQueryClient();
  const modules = useModules();
  const searchOn = modules.isOn("search");
  const sortingOn = modules.isOn("sorting");
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchHits, setSearchHits] = useState<SearchHit[] | null>(null);

  const [projName, setProjName] = useState("");
  const [projFolder, setProjFolder] = useState("");
  const [projKeywords, setProjKeywords] = useState("");
  const [searching, setSearching] = useState(false);
  const [filters, setFilters] = useState<SearchFilters>({});
  // Asked only beside search results: what is not read yet cannot be found by its text.
  const workloadQuery = useQuery({
    queryKey: ["workload", "status"],
    queryFn: () => api.workload(),
    enabled: searchHits !== null,
    refetchInterval: 15000,
    gcTime: 0,
  });
  const [startingNow, setStartingNow] = useState(false);
  const unread = workloadQuery.data?.waiting_to_read ?? 0;
  const [creatingProject, setCreatingProject] = useState(false);
  const [busyIds, setBusyIds] = useState<ReadonlySet<string>>(new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const [noticeIsError, setNoticeIsError] = useState(false);

  // gcTime 0: nothing kept from an earlier visit is shown as the current state.
  const projectsQuery = useQuery({ queryKey: [...GROUP, "projects"], queryFn: api.listProjects, gcTime: 0 });
  const categoriesQuery = useQuery({ queryKey: [...GROUP, "categories"], queryFn: api.listCategories, gcTime: 0 });
  const assetsQuery = useQuery({
    queryKey: [...GROUP, "assets", statusFilter],
    queryFn: () => api.listAssets({ status: statusFilter || undefined }),
    gcTime: 0,
  });
  const projects = projectsQuery.data ?? [];
  const categories = categoriesQuery.data ?? [];

  // Rows keep their place while a filter is shown: the list is ordered by last change, and a
  // scan must not move another file's button under the pointer. New rows go to the end.
  const places = useRef({ filter: "", seen: new Map<string, number>() });
  const assets = useMemo(() => {
    if (places.current.filter !== statusFilter) places.current = { filter: statusFilter, seen: new Map() };
    const { seen } = places.current;
    const list = assetsQuery.data ?? [];
    for (const a of list) if (!seen.has(a.id)) seen.set(a.id, seen.size);
    return [...list].sort((a, b) => seen.get(a.id)! - seen.get(b.id)!);
  }, [assetsQuery.data, statusFilter]);

  const queries = [projectsQuery, categoriesQuery, assetsQuery];
  const failure = queries.find((q) => q.error)?.error;
  const mayBeOld = queries.some((q) => q.isRefetchError);

  const lookAgain = () => queryClient.invalidateQueries({ queryKey: GROUP });

  const say = (text: string) => {
    setNoticeIsError(false);
    setNotice(text);
  };
  const sayError = (err: unknown) => {
    setNoticeIsError(true);
    setNotice(errorMessage(err));
  };

  // Only the answer to the newest search is shown.
  const newest = useRef(0);
  const runSearch = async (query: string, narrowing: SearchFilters) => {
    const mine = ++newest.current;
    setSearching(true);
    try {
      const hits = await api.hybridSearch(query, narrowing);
      if (mine !== newest.current) return;
      setSearchHits(hits);
      setNotice(null);
    } catch (err) {
      if (mine !== newest.current) return;
      setSearchHits(null);
      sayError(err);
    } finally {
      if (mine === newest.current) setSearching(false);
    }
  };

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) {
      setSearchHits(null);
      return;
    }
    await runSearch(searchQuery, filters);
  };

  useEffect(() => {
    if (!asked) return;
    setSearchQuery(asked.query);
    setFilters({}); // the top box searches everything, like a first search here
    void runSearch(asked.query, {});
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once for each thing asked
  }, [asked]);

  const handleCreateProject = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!projName.trim()) return;
    setCreatingProject(true);
    try {
      await api.createProject({
        name: projName,
        canonical_folder: projFolder || undefined,
        keywords: projKeywords
          .split(",")
          .map((k) => k.trim())
          .filter(Boolean),
      });
      setProjName("");
      setProjFolder("");
      setProjKeywords("");
      say("Project created.");
      await lookAgain();
    } catch (err) {
      sayError(err);
    } finally {
      setCreatingProject(false);
    }
  };

  /** A row stays locked until the list has been loaded again after its action. */
  const act = async (assetId: string, run: () => Promise<string>) => {
    setBusyIds((prev) => new Set(prev).add(assetId));
    try {
      say(await run());
    } catch (err) {
      sayError(err);
    } finally {
      await lookAgain();
      setBusyIds((prev) => new Set([...prev].filter((id) => id !== assetId)));
    }
  };

  const handleUnlink = (asset: Asset, link: AssetLink) => {
    const warning = link.private
      ? "\nThis link keeps the file private. After this its text may be sent to cloud AI, unless something else keeps it private."
      : "";
    if (!window.confirm(`Remove "${asset.filename}" from "${link.name}"? The file stays where it is.${warning}`)) return;
    void act(asset.id, async () => {
      await api.unlinkAsset(asset.id, link);
      return `Removed from ${link.name}.`;
    });
  };

  const handleLink = async (assetId: string, encodedTarget: string) => {
    if (!encodedTarget) return;
    const [targetType, targetId] = encodedTarget.split(":") as ["PROJECT" | "CATEGORY", string];
    await act(assetId, async () => {
      await api.linkAsset(assetId, targetType, targetId);
      return "Asset linked and verified.";
    });
  };

  // Only a file that was indexed is sorted, and the message says how both ended.
  const handleIndexAndClassify = (assetId: string) =>
    act(assetId, async () => {
      const indexed = await api.indexAsset(assetId);
      if (indexed.status !== "indexed") {
        return NOT_INDEXED[indexed.reason ?? ""] ?? "Not indexed: reading the file did not finish.";
      }
      if (!sortingOn) return "Asset indexed.";
      try {
        const sorted = await api.classifyAsset(assetId);
        return SORTED[sorted.final_status ?? ""] ?? "Asset indexed, but sorting did not finish.";
      } catch (err) {
        return `Asset indexed, but sorting failed: ${errorMessage(err)}`;
      }
    });

  return (
    <div className="space-y-5">
      {mayBeOld && (
        <div role="alert" className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-4 py-2 text-sm text-amber-200">
          Could not refresh ({errorMessage(failure)}). What you see may be old.{" "}
          <button type="button" onClick={lookAgain} className="underline">
            Try again
          </button>
        </div>
      )}
      {!mayBeOld && failure && (
        <div role="alert" className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-2 text-sm text-rose-200">
          Could not load your files ({errorMessage(failure)}).{" "}
          <button type="button" onClick={lookAgain} className="underline">
            Try again
          </button>
        </div>
      )}
      {notice && (
        <div
          className={`rounded-xl border px-4 py-2 text-sm ${
            noticeIsError
              ? "border-rose-500/30 bg-rose-500/10 text-rose-200"
              : "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
          }`}
        >
          {notice}
        </div>
      )}

      {/* Hybrid Search */}
      {!searchOn && <SwitchedOffNotice detail="Searching your files is off." />}
      {searchOn && (
      <form onSubmit={handleSearch} className="surface-card flex flex-wrap gap-2 rounded-2xl p-3">
        <div className="relative min-w-[220px] flex-1">
          <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
          <input
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search across all Projects & Personal files by meaning or filename..."
            className="w-full rounded-xl border border-white/10 bg-black/40 py-2 pl-9 pr-3 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-hidden"
          />
        </div>
        <button
          disabled={searching}
          className="rounded-xl bg-linear-to-r/srgb from-violet-600 to-indigo-600 px-4 py-2 text-sm font-medium text-white hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50"
        >
          {searching ? "Searching..." : "Search"}
        </button>
        {searchHits && (
          <button
            type="button"
            onClick={() => {
              setSearchHits(null);
              setSearchQuery("");
              setFilters({});
            }}
            className="rounded-xl border border-white/10 bg-white/4 px-3 py-2 text-sm text-slate-300 hover:bg-white/8"
          >
            Clear
          </button>
        )}
      </form>
      )}

      {searchOn && (
        <SearchNarrowing
          query={searchQuery}
          filters={filters}
          onFilters={setFilters}
          projects={projectsQuery.data}
          categories={categoriesQuery.data}
          busy={searching}
          onRun={async (saved) => {
            // The form shows what the saved search holds, so it can be changed and run again.
            setSearchQuery(saved.query);
            setFilters(saved.filters);
            setSearching(true);
            try {
              setSearchHits(await api.runSavedSearch(saved.id));
              setNotice(null);
            } catch (err) {
              sayError(err);
            } finally {
              setSearching(false);
            }
          }}
        />
      )}

      {searchOn && searchHits && (
        <div className="surface-card rounded-2xl border border-indigo-400/30 p-4">
          <h2 className="mb-3 font-display text-sm font-bold text-indigo-300">
            Search Results ({searchHits.length})
          </h2>
          {unread > 0 && (
            <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-amber-200">
              <span>{unread === 1 ? "1 file is not read yet." : `${unread.toLocaleString()} files are not read yet.`}</span>
              <button
                type="button"
                disabled={startingNow || !!workloadQuery.data?.paused}
                onClick={async () => {
                  setStartingNow(true);
                  try {
                    queryClient.setQueryData(["workload", "status"], await api.runWorkloadNow());
                  } catch (err) {
                    setNotice(errorMessage(err));
                  } finally {
                    setStartingNow(false);
                  }
                }}
                className="rounded-lg border border-white/10 bg-white/4 px-2.5 py-1 text-slate-200 hover:bg-white/8 disabled:opacity-50"
              >
                Run now
              </button>
              {workloadQuery.data?.paused && <span>Reading is paused.</span>}
              {workloadQuery.data?.run_now_until && <span>Reading now.</span>}
            </div>
          )}
          <div className="divide-y divide-white/6">
            {searchHits.map((h) => (
              <SearchResult key={h.asset_id} hit={h} />
            ))}
            {searchHits.length === 0 && <p className="text-xs text-slate-400">No file matches.</p>}
          </div>
        </div>
      )}

      {/* Projects & Categories Grid */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="surface-card rounded-2xl p-5">
          <h2 className="mb-3 flex items-center gap-2 font-display text-sm font-bold text-white">
            <FolderKanban className="h-4 w-4 text-sky-400" /> Active Projects ({projects.length})
          </h2>
          <form onSubmit={handleCreateProject} className="mb-3 grid grid-cols-1 gap-2 sm:grid-cols-3">
            <input
              value={projName}
              onChange={(e) => setProjName(e.target.value)}
              placeholder="Project name"
              className="rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 text-xs text-white placeholder-slate-500"
            />
            <input
              value={projFolder}
              onChange={(e) => setProjFolder(e.target.value)}
              placeholder="Main folder (optional)"
              className="rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 text-xs text-white placeholder-slate-500"
            />
            <div className="flex gap-1">
              <input
                value={projKeywords}
                onChange={(e) => setProjKeywords(e.target.value)}
                placeholder="Keywords (comma)"
                className="w-full rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 text-xs text-white placeholder-slate-500"
              />
              <button
                disabled={creatingProject}
                className="rounded-lg bg-indigo-600 px-2.5 text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                <Plus className="h-4 w-4" />
              </button>
            </div>
          </form>
          <div className="flex flex-wrap gap-2">
            {projects.map((p) => (
              <span
                key={p.id}
                className="surface-inset rounded-lg px-3 py-1 text-xs font-medium text-slate-200"
              >
                {p.name}
              </span>
            ))}
          </div>
          <ProjectNaming
            projects={projects}
            onSaved={(message) => {
              say(message);
              void lookAgain();
            }}
          />
        </div>

        <NamesAlike group={GROUP[0]} />

        <div className="surface-card rounded-2xl p-5">
          <h2 className="mb-3 font-display text-sm font-bold text-white">
            Personal Categories ({categories.length})
          </h2>
          <div className="flex flex-wrap gap-2">
            {categories.map((c) => (
              <span
                key={c.id}
                className="surface-inset inline-flex items-center gap-1 rounded-lg px-3 py-1 text-xs text-slate-200"
              >
                {c.is_sensitive && <ShieldAlert className="h-3.5 w-3.5 text-emerald-400" />}
                {c.name}
              </span>
            ))}
          </div>
        </div>
      </div>

      {/* Project Timeline & Weekly Digest */}
      {modules.ready && modules.isOn("timeline") && <ProjectTimelinePanel />}

      {/* Asset Browser & Inbox Triage */}
      <div className="surface-card rounded-2xl p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-display text-sm font-bold text-white">Your files</h2>
          <div className="flex flex-wrap gap-1.5 text-xs">
            {["", "INBOX", "LINKED", "INDEXED", "MISSING", "QUARANTINED"].map((st) => (
              <button
                key={st || "ALL"}
                type="button"
                onClick={() => setStatusFilter(st)}
                className={`rounded-lg px-2.5 py-1 font-mono text-[11px] transition ${
                  statusFilter === st
                    ? "bg-indigo-600 text-white"
                    : "border border-white/10 bg-white/3 text-slate-300 hover:bg-white/8"
                }`}
              >
                {st || "ALL"}
              </button>
            ))}
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-white/8 font-mono text-[11px] uppercase text-slate-400">
              <tr>
                <th className="py-2 pr-3">File</th>
                <th className="py-2 pr-3">Size</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2 pr-3">Connect to Project / Personal</th>
                <th className="py-2 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {assets.map((a) => (
                <tr key={a.id} className="hover:bg-white/2">
                  <td className="py-2.5 pr-3">
                    <div className="font-medium text-slate-100"><PathText value={a.filename} /></div>
                    <div className="max-w-md truncate font-mono text-[11px] text-slate-500">
                      <PathText value={a.full_path} />
                    </div>
                    {a.read_note && <div className="max-w-md text-[11px] text-amber-300">{a.read_note}</div>}
                    <CloudRelease asset={a} onDone={() => void assetsQuery.refetch()} />
                  </td>
                  <td className="py-2.5 pr-3 font-mono text-slate-300 tabular-nums">
                    {formatBytes(a.size_bytes)}
                  </td>
                  <td className="py-2.5 pr-3">
                    <span className="rounded-md bg-white/6 px-2 py-0.5 font-mono text-[11px] text-slate-200">
                      {a.status}
                    </span>
                    {a.text_source === "cloud_only" && (
                      <span
                        title="It exists only in your cloud. Nothing was downloaded; open it in OneDrive to read it."
                        className="ml-1 rounded-md bg-sky-500/15 px-2 py-0.5 font-mono text-[11px] text-sky-300"
                      >
                        Online only
                      </span>
                    )}
                  </td>
                  <td className="py-2.5 pr-3">
                    {a.links.length > 0 && (
                      <ul className="mb-1 flex flex-wrap gap-1">
                        {a.links.map((link) => (
                          <li
                            key={`${link.target_type}:${link.target_id}`}
                            className="inline-flex items-center gap-1 rounded-md bg-indigo-500/15 px-2 py-0.5 text-[11px] text-indigo-200"
                          >
                            {link.name}
                            <button
                              type="button"
                              aria-label={`Remove from ${link.name}`}
                              title="Remove this link"
                              disabled={busyIds.has(a.id) || assetsQuery.isRefetchError}
                              onClick={() => handleUnlink(a, link)}
                              className="text-indigo-300 hover:text-white disabled:opacity-50"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                    <select
                      value=""
                      disabled={busyIds.has(a.id) || assetsQuery.isRefetchError}
                      onChange={(e) => handleLink(a.id, e.target.value)}
                      className="rounded-lg border border-white/10 bg-black/50 px-2 py-1 text-xs text-slate-200 disabled:opacity-50"
                    >
                      <option value="">Link to...</option>
                      <optgroup label="Projects">
                        {projects.map((p) => (
                          <option key={p.id} value={`PROJECT:${p.id}`}>
                            {p.name}
                          </option>
                        ))}
                      </optgroup>
                      <optgroup label="Personal Categories">
                        {categories.map((c) => (
                          <option key={c.id} value={`CATEGORY:${c.id}`}>
                            {c.name}
                          </option>
                        ))}
                      </optgroup>
                    </select>
                  </td>
                  <td className="py-2.5 text-right">
                    <button
                      type="button"
                      disabled={busyIds.has(a.id) || assetsQuery.isRefetchError}
                      onClick={() => handleIndexAndClassify(a.id)}
                      className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-sky-300 hover:bg-white/10 disabled:opacity-50"
                    >
                      <Sparkles className="h-3 w-3" />{" "}
                      {busyIds.has(a.id) ? "Processing..." : sortingOn ? "Read and sort" : "Read"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
