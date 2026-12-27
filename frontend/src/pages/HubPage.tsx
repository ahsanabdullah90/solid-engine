import React, { useEffect, useState } from "react";
import { FolderKanban, Plus, Search, ShieldAlert, Sparkles } from "lucide-react";
import { api, Asset, Category, formatBytes, Project } from "../api/client";
import ProjectTimelinePanel from "../components/ProjectTimelinePanel";
import SwitchedOffNotice from "../components/SwitchedOffNotice";
import { useModules } from "../components/useModules";

export default function HubPage() {
  const modules = useModules();
  const searchOn = modules.isOn("search");
  const sortingOn = modules.isOn("sorting");
  const [projects, setProjects] = useState<Project[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [assets, setAssets] = useState<Asset[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchHits, setSearchHits] = useState<
    Array<{
      asset_id: string;
      filename: string;
      full_path: string;
      status: string;
      score: number;
      preview: string | null;
    }> | null
  >(null);

  const [projName, setProjName] = useState("");
  const [projFolder, setProjFolder] = useState("");
  const [projKeywords, setProjKeywords] = useState("");
  const [searching, setSearching] = useState(false);
  const [creatingProject, setCreatingProject] = useState(false);
  const [busyAssetId, setBusyAssetId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [noticeIsError, setNoticeIsError] = useState(false);

  const loadHub = async () => {
    const [p, c, a] = await Promise.all([
      api.listProjects(),
      api.listCategories(),
      api.listAssets({ status: statusFilter || undefined }),
    ]);
    setProjects(p);
    setCategories(c);
    setAssets(a);
  };

  useEffect(() => {
    loadHub().catch((e) => {
      setNoticeIsError(true);
      setNotice(String(e));
    });
  }, [statusFilter]);

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) {
      setSearchHits(null);
      return;
    }
    setSearching(true);
    try {
      const hits = await api.hybridSearch(searchQuery);
      setSearchHits(hits);
      setNoticeIsError(false);
    } catch (err) {
      setNoticeIsError(true);
      setNotice(String(err));
    } finally {
      setSearching(false);
    }
  };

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
      setNoticeIsError(false);
      setNotice("Project created.");
      await loadHub();
    } catch (err) {
      setNoticeIsError(true);
      setNotice(String(err));
    } finally {
      setCreatingProject(false);
    }
  };

  const handleLink = async (assetId: string, encodedTarget: string) => {
    if (!encodedTarget) return;
    setBusyAssetId(assetId);
    try {
      const [targetType, targetId] = encodedTarget.split(":") as ["PROJECT" | "CATEGORY", string];
      await api.linkAsset(assetId, targetType, targetId);
      setNoticeIsError(false);
      setNotice("Asset linked and verified.");
      await loadHub();
    } catch (err) {
      setNoticeIsError(true);
      setNotice(String(err));
    } finally {
      setBusyAssetId(null);
    }
  };

  const handleIndexAndClassify = async (assetId: string) => {
    setBusyAssetId(assetId);
    try {
      await api.indexAsset(assetId);
      if (sortingOn) await api.classifyAsset(assetId);
      setNoticeIsError(false);
      setNotice(sortingOn ? "Asset indexed and classified." : "Asset indexed.");
      await loadHub();
    } catch (err) {
      setNoticeIsError(true);
      setNotice(String(err));
    } finally {
      setBusyAssetId(null);
    }
  };

  return (
    <div className="space-y-5">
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
          {searching ? "Searching..." : "Hybrid Search"}
        </button>
        {searchHits && (
          <button
            type="button"
            onClick={() => {
              setSearchHits(null);
              setSearchQuery("");
            }}
            className="rounded-xl border border-white/10 bg-white/4 px-3 py-2 text-sm text-slate-300 hover:bg-white/8"
          >
            Clear
          </button>
        )}
      </form>
      )}

      {searchOn && searchHits && (
        <div className="surface-card rounded-2xl border border-indigo-400/30 p-4">
          <h2 className="mb-3 font-display text-sm font-bold text-indigo-300">
            Search Results ({searchHits.length})
          </h2>
          <div className="divide-y divide-white/6">
            {searchHits.map((h) => (
              <div key={h.asset_id} className="py-2.5">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-white">{h.filename}</span>
                  <span className="font-mono text-xs text-slate-400 tabular-nums">
                    RRF {h.score.toFixed(4)} · {h.status}
                  </span>
                </div>
                <p className="font-mono text-xs text-slate-400">{h.full_path}</p>
                {h.preview && (
                  <p className="mt-1 line-clamp-2 text-xs text-slate-300">{h.preview}</p>
                )}
              </div>
            ))}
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
              placeholder="Canonical folder (optional)"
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
        </div>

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
          <h2 className="font-display text-sm font-bold text-white">Tracked Assets</h2>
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
                    <div className="font-medium text-slate-100">{a.filename}</div>
                    <div className="max-w-md truncate font-mono text-[11px] text-slate-500">
                      {a.full_path}
                    </div>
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
                    <select
                      value=""
                      disabled={busyAssetId === a.id}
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
                      disabled={busyAssetId === a.id}
                      onClick={() => handleIndexAndClassify(a.id)}
                      className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-sky-300 hover:bg-white/10 disabled:opacity-50"
                    >
                      <Sparkles className="h-3 w-3" />{" "}
                      {busyAssetId === a.id ? "Processing..." : sortingOn ? "Index & Classify" : "Index"}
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
