import React, { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { CalendarDays, Clock, Sparkles } from "lucide-react";
import { api, errorMessage } from "../api/client";

export default function ProjectTimelinePanel() {
  const [selectedId, setSelectedId] = useState<string>("");
  const [tab, setTab] = useState<"timeline" | "digest">("timeline");
  // The recap is asked of the cloud by a button only, so it is never part of a query: a query
  // would ask again on every live event.
  const [recap, setRecap] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [recapError, setRecapError] = useState<string | null>(null);

  const projectsQuery = useQuery({ queryKey: ["hub", "projects"], queryFn: api.listProjects, gcTime: 0 });
  const timelineQuery = useQuery({
    queryKey: ["hub", "timeline", selectedId],
    queryFn: () => api.projectTimeline(selectedId),
    enabled: tab === "timeline" && !!selectedId,
    gcTime: 0,
  });
  const digestQuery = useQuery({
    queryKey: ["hub", "digest"],
    queryFn: () => api.weeklyDigest(false),
    enabled: tab === "digest",
    gcTime: 0,
  });
  const projects = projectsQuery.data ?? [];
  const events = timelineQuery.data?.events ?? [];
  const digest = digestQuery.data;
  const shown = tab === "timeline" ? timelineQuery : digestQuery;

  // The first project is chosen once; a project made later does not take its place.
  const first = projectsQuery.data?.[0]?.id;
  useEffect(() => {
    if (first) setSelectedId((chosen) => chosen || first);
  }, [first]);

  const askRecap = async () => {
    setAsking(true);
    setRecapError(null);
    try {
      setRecap((await api.weeklyDigest(true)).ai_recap);
    } catch (err) {
      setRecapError(errorMessage(err));
    } finally {
      setAsking(false);
    }
  };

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

      {shown.isError && (
        <p role="alert" className="text-xs text-amber-200">
          {shown.data ? "Could not refresh" : "Could not load this"} ({errorMessage(shown.error)}).
          {shown.data ? " What you see may be old." : ""}
        </p>
      )}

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

          {timelineQuery.isLoading || (timelineQuery.isError && !timelineQuery.data) ? null : events.length === 0 ? (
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
              onClick={askRecap}
              disabled={asking}
              className="inline-flex items-center gap-1 rounded-lg bg-violet-600/20 px-3 py-1.5 text-violet-200 hover:bg-violet-600/30 disabled:opacity-50"
            >
              <Sparkles className="h-3.5 w-3.5" /> Add DeepSeek Executive Recap
            </button>
          </div>
          {recapError && <p role="alert" className="text-rose-300">{recapError}</p>}
          {digest && (
            <pre className="whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950 p-4 font-sans text-slate-200">
              {digest.markdown}
            </pre>
          )}
          {recap && (
            <div className="rounded-lg border border-violet-500/30 bg-violet-500/10 p-4 text-violet-100 whitespace-pre-wrap">
              <strong>Executive Recap:</strong>{"\n"}{recap}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
