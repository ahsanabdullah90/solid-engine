import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Timer } from "lucide-react";
import { api, errorMessage, WorkloadStatus } from "../api/client";

const SCHEDULE_LABELS: Record<WorkloadStatus["schedule"], string> = {
  anytime: "Anytime (low priority)",
  idle: "When the PC is idle (recommended)",
  night: "Only at night (10 PM–7 AM)",
};

const APPROVAL_HELP: Record<WorkloadStatus["approval_mode"], string> = {
  manual:
    "Manual: nothing is linked or moved until you approve it in the Inbox. Your own switched-on rules still apply.",
  auto: "Automatic: confident matches are linked on their own; unsure ones go to the Inbox. Moving files always asks.",
};

function stateLine(w: WorkloadStatus): string {
  if (w.state === "paused") return "Paused";
  if (w.state === "up_to_date") return "Up to date";
  if (w.state === "working") return "Working";
  return w.reason || "Waiting";
}

function untilTime(value: string): string {
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** Every query for this panel starts with the "workload" group (api/liveEvents.ts). */
const STATUS = ["workload", "status"] as const;

export default function WorkloadPanel() {
  const queryClient = useQueryClient();
  // gcTime 0: a state kept from an earlier visit is never shown as the current one.
  const query = useQuery({ queryKey: STATUS, queryFn: () => api.workload(), refetchInterval: 15000, gcTime: 0 });
  const status = query.data;
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  /** The controls stay off until the state shown is the one after the action. */
  const act = async (fn: () => Promise<WorkloadStatus | null>) => {
    setBusy(true);
    setActionError(null);
    try {
      const next = await fn();
      await queryClient.cancelQueries({ queryKey: STATUS }); // an older answer must not come after
      if (next) queryClient.setQueryData(STATUS, next);
      else await query.refetch();
    } catch (err) {
      setActionError(errorMessage(err));
      await query.refetch();
    } finally {
      setBusy(false);
    }
  };
  const stale = busy || query.isRefetchError;
  const error = actionError ?? (query.isLoadingError ? errorMessage(query.error) : null);

  const paused = status?.paused ?? false;

  return (
    <div className="surface-card rounded-2xl p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 font-display text-base font-bold text-white">
          <Timer className="h-5 w-5 text-teal-400" /> Background work
        </h2>
        <button
          type="button"
          disabled={stale || !status}
          onClick={() => act(() => api.setWatchersPaused(!paused).then(() => null))}
          className={`flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-medium disabled:opacity-50 ${
            paused
              ? "border-emerald-400/30 bg-emerald-500/10 text-emerald-200"
              : "border-amber-400/30 bg-amber-500/10 text-amber-200"
          }`}
        >
          {paused ? <Play className="h-3 w-3" /> : <Pause className="h-3 w-3" />}
          {paused ? "Resume" : "Pause everything"}
        </button>
      </div>

      {error && (
        <div className="mb-3 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}

      {query.isRefetchError && (
        <div role="alert" className="mb-3 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          Could not refresh ({errorMessage(query.error)}). What you see may be old.{" "}
          <button type="button" onClick={() => void query.refetch()} className="underline">
            Try again
          </button>
        </div>
      )}

      {status?.full_drive && (
        <div role="alert" className="mb-3 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          Reading and sorting are stopped: drive {status.full_drive} is full. Make room and they go on by themselves.
        </div>
      )}

      {status ? (
        <>
          <div className="text-sm font-medium text-white">{stateLine(status)}</div>
          <div className="mt-0.5 font-mono text-[11px] text-slate-400">
            {status.waiting_to_read} waiting to be read · {status.read} read · {status.listed_only} listed only
          </div>

          <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
            <label className="block text-xs text-slate-300">
              When to read files
              <select
                aria-label="Schedule"
                value={status.schedule}
                disabled={stale}
                onChange={(e) =>
                  act(() => api.updateWorkload({ schedule: e.target.value as WorkloadStatus["schedule"] }))
                }
                className="mt-1 w-full rounded-xl border border-white/10 bg-black/40 px-2.5 py-1.5 text-sm text-slate-200 disabled:opacity-50"
              >
                {(Object.keys(SCHEDULE_LABELS) as WorkloadStatus["schedule"][]).map((k) => (
                  <option key={k} value={k}>
                    {SCHEDULE_LABELS[k]}
                  </option>
                ))}
              </select>
            </label>

            <div className="text-xs text-slate-300">
              <div className="flex items-center justify-between gap-2">
                <span>Approvals: {status.approval_mode === "auto" ? "Automatic" : "Manual"}</span>
                <button
                  type="button"
                  role="switch"
                  aria-checked={status.approval_mode === "auto"}
                  aria-label="Automatic approvals"
                  disabled={stale}
                  onClick={() =>
                    act(() =>
                      api.updateWorkload({ approval_mode: status.approval_mode === "auto" ? "manual" : "auto" })
                    )
                  }
                  className={`relative h-5 w-9 rounded-full transition-colors disabled:opacity-50 ${
                    status.approval_mode === "auto" ? "bg-emerald-500" : "bg-slate-700"
                  }`}
                >
                  <span
                    className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all ${
                      status.approval_mode === "auto" ? "left-4" : "left-0.5"
                    }`}
                  />
                </button>
              </div>
              <p className="mt-1 text-slate-400">{APPROVAL_HELP[status.approval_mode]}</p>
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-3">
            <button
              type="button"
              disabled={stale || paused}
              onClick={() => act(() => api.runWorkloadNow())}
              className="rounded-xl border border-white/15 bg-white/6 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/10 disabled:opacity-50"
            >
              Run now
            </button>
            <span className="text-xs text-slate-400">
              {status.run_now_until
                ? `Running now until ${untilTime(status.run_now_until)}`
                : "Ignores the schedule and busy check for 30 minutes."}
            </span>
          </div>
        </>
      ) : (
        !error && <div className="text-xs text-slate-400">Checking…</div>
      )}
    </div>
  );
}
