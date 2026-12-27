import React, { useEffect, useState } from "react";
import { CalendarDays, Clock, Sparkles } from "lucide-react";
import { api, Project } from "../api/client";

interface TimelineEvent {
  timestamp: string;
  event_type: string;
  title: string;
  detail: string;
  asset_id: string | null;
}

export default function ProjectTimelinePanel() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [events, setEvents] = useState<TimelineEvent[]>([]);
  const [digest, setDigest] = useState<{ markdown: string; ai_recap: string | null } | null>(null);
  const [tab, setTab] = useState<"timeline" | "digest">("timeline");

  useEffect(() => {
    api.listProjects().then((list) => {
      setProjects(list);
      if (list.length > 0) setSelectedId(list[0].id);
    });
  }, []);

  useEffect(() => {
    if (!selectedId || tab !== "timeline") return;
    fetch(`/api/projects/${selectedId}/timeline?days=30`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => setEvents(d?.events || []));
  }, [selectedId, tab]);

  const loadDigest = async (withAi: boolean) => {
    const res = await fetch(`/api/digest/weekly?days=7&use_ai_summary=${withAi}`);
    if (res.ok) setDigest(await res.json());
  };

  useEffect(() => {
    if (tab === "digest" && !digest) loadDigest(false);
  }, [tab]);

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900 p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 font-medium text-white">
          <CalendarDays className="h-5 w-5 text-sky-400" />
          <span>Project Timeline &amp; Weekly Digest</span>
        </div>
        <div className="flex gap-1.5 text-xs">
          <button
            onClick={() => setTab("timeline")}
            className={`rounded-lg px-3 py-1.5 ${tab === "timeline" ? "bg-sky-600 text-white" : "bg-slate-800 text-slate-300"}`}
          >
            Project Timeline
          </button>
          <button
            onClick={() => setTab("digest")}
            className={`rounded-lg px-3 py-1.5 ${tab === "digest" ? "bg-sky-600 text-white" : "bg-slate-800 text-slate-300"}`}
          >
            Weekly Digest
          </button>
        </div>
      </div>

      {tab === "timeline" ? (
        <div className="space-y-3">
          <select
            value={selectedId}
            onChange={(e) => setSelectedId(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-200"
          >
            {projects.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>

          {events.length === 0 ? (
            <p className="text-xs text-slate-500">No recent activity recorded for this project in the last 30 days.</p>
          ) : (
            <div className="relative space-y-3 border-l border-slate-800 pl-4">
              {events.map((ev, i) => (
                <div key={i} className="relative text-xs">
                  <span className="absolute left-[-21px] top-1 h-2.5 w-2.5 rounded-full bg-sky-500" />
                  <div className="flex items-center gap-2 text-slate-400">
                    <Clock className="h-3 w-3" />
                    <span>{new Date(ev.timestamp).toLocaleString()}</span>
                    <span className="rounded-sm bg-slate-800 px-1.5 py-0.5 text-[10px] text-sky-300">{ev.event_type}</span>
                  </div>
                  <div className="mt-0.5 font-medium text-slate-100">{ev.title}</div>
                  {ev.detail && <div className="truncate text-slate-400">{ev.detail}</div>}
                </div>
              ))}
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-3 text-xs">
          <div className="flex justify-end">
            <button
              onClick={() => loadDigest(true)}
              className="inline-flex items-center gap-1 rounded-lg bg-violet-600/20 px-3 py-1.5 text-violet-200 hover:bg-violet-600/30"
            >
              <Sparkles className="h-3.5 w-3.5" /> Add DeepSeek Executive Recap
            </button>
          </div>
          {digest && (
            <>
              <pre className="whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950 p-4 font-sans text-slate-200">
                {digest.markdown}
              </pre>
              {digest.ai_recap && (
                <div className="rounded-lg border border-violet-500/30 bg-violet-500/10 p-4 text-violet-100 whitespace-pre-wrap">
                  <strong>Executive Recap:</strong>{"\n"}{digest.ai_recap}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
