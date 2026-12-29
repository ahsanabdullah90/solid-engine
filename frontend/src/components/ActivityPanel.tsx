import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ListChecks } from "lucide-react";
import { api, errorMessage, formatBytes } from "../api/client";

const PAGE = 50;

const OUTCOMES: Record<string, string> = {
  started: "Not known: the app stopped during this send",
  sent: "Sent",
  failed: "Failed",
  not_sent: "Not sent",
};

/** The chosen days as moments on this PC's clock; "to" includes its whole day. */
function period(from: string, to: string): Record<string, string> {
  const query: Record<string, string> = {};
  if (from) query.since = new Date(`${from}T00:00`).toISOString();
  if (to) {
    const end = new Date(`${to}T00:00`);
    end.setDate(end.getDate() + 1);
    query.until = end.toISOString();
  }
  return query;
}

function took(ms: number): string {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

const field = "rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-xs text-slate-200";
const head = "border-b border-white/8 font-mono text-[11px] uppercase text-slate-400";

/** The log of what was done, and the list of what left this PC. Both stay on this PC. */
export default function ActivityPanel() {
  const [list, setList] = useState<"activity" | "sent">("activity");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [action, setAction] = useState("");
  const [result, setResult] = useState("");
  const [who, setWho] = useState("you"); // a scan writes many rows of the app's own
  const [outcome, setOutcome] = useState("");
  const [offset, setOffset] = useState(0);

  const filters = new URLSearchParams(period(from, to));
  if (list === "activity") {
    if (action.trim()) filters.set("action", action.trim());
    if (result) filters.set("result", result);
    if (who) filters.set("actor", who);
  } else if (outcome) {
    filters.set("outcome", outcome);
  }
  const page = new URLSearchParams(filters);
  page.set("limit", String(PAGE));
  page.set("offset", String(offset));

  const activity = useQuery({
    queryKey: ["activity", page.toString()],
    queryFn: () => api.activity(page.toString()),
    enabled: list === "activity",
    placeholderData: keepPreviousData,
    gcTime: 0,
  });
  const sent = useQuery({
    queryKey: ["sent", page.toString()],
    queryFn: () => api.sentRecords(page.toString()),
    enabled: list === "sent",
    placeholderData: keepPreviousData,
    gcTime: 0,
  });
  const shown = list === "activity" ? activity : sent;
  const total = shown.data?.total ?? 0;
  const exportAddress = `/api/${list}/export?${filters.toString()}`;

  /** A new filter starts again at the newest. */
  const choose = (set: (value: string) => void) => (value: string) => {
    set(value);
    setOffset(0);
  };

  const tab = (key: "activity" | "sent", label: string) => (
    <button
      type="button"
      aria-pressed={list === key}
      onClick={() => {
        setList(key);
        setOffset(0);
      }}
      className={`rounded-lg px-3 py-1 text-xs ${
        list === key ? "bg-sky-500/20 text-sky-200" : "text-slate-400 hover:bg-white/5"
      }`}
    >
      {label}
    </button>
  );

  return (
    <div className="surface-card rounded-2xl p-5">
      <h2 className="mb-3 flex items-center gap-2 font-display text-sm font-bold text-white">
        <ListChecks className="h-4 w-4 text-sky-400" /> Activity
      </h2>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {tab("activity", "All actions")}
        {tab("sent", "What left this PC")}
        <label className="ml-2 text-xs text-slate-400">
          From <input type="date" value={from} onChange={(e) => choose(setFrom)(e.target.value)} className={field} />
        </label>
        <label className="text-xs text-slate-400">
          To <input type="date" value={to} onChange={(e) => choose(setTo)(e.target.value)} className={field} />
        </label>
        {list === "activity" ? (
          <>
            <select aria-label="Who" value={who} onChange={(e) => choose(setWho)(e.target.value)} className={field}>
              <option value="you">You</option>
              <option value="app">App</option>
              <option value="rule">Rule</option>
              <option value="">Everyone</option>
            </select>
            <input
              aria-label="Action contains"
              placeholder="Action contains…"
              value={action}
              onChange={(e) => choose(setAction)(e.target.value)}
              className={field}
            />
            <select aria-label="Result" value={result} onChange={(e) => choose(setResult)(e.target.value)} className={field}>
              <option value="">Any result</option>
              <option value="done">Done</option>
              <option value="refused">Refused</option>
              <option value="failed">Failed</option>
            </select>
          </>
        ) : (
          <select aria-label="Outcome" value={outcome} onChange={(e) => choose(setOutcome)(e.target.value)} className={field}>
            <option value="">Any outcome</option>
            {Object.entries(OUTCOMES).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        )}
        <a href={exportAddress} download className="ml-auto text-xs text-sky-300 underline">
          Export as CSV
        </a>
      </div>

      {shown.isError && (
        <div role="alert" className="mb-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-sm text-amber-200">
          Could not load this list ({errorMessage(shown.error)}).{shown.data && " What you see may be old."}{" "}
          <button type="button" onClick={() => void shown.refetch()} className="underline">
            Try again
          </button>
        </div>
      )}
      {shown.isLoading && <p className="text-xs text-slate-400">Loading…</p>}
      {shown.data && total === 0 && <p className="text-xs text-slate-400">Nothing here for these filters.</p>}

      <div className="overflow-x-auto">
        {list === "activity" && activity.data && total > 0 && (
          <table className="w-full text-left text-xs">
            <thead className={head}>
              <tr>
                <th className="py-2 pr-3">Time</th>
                <th className="py-2 pr-3">Who</th>
                <th className="py-2 pr-3">Action</th>
                <th className="py-2 pr-3">On</th>
                <th className="py-2 pr-3">Result</th>
                <th className="py-2 text-right">Took</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5 text-slate-300">
              {activity.data.entries.map((e) => (
                <tr key={e.id}>
                  <td className="py-2 pr-3 text-slate-400">{new Date(e.at).toLocaleString()}</td>
                  <td className="py-2 pr-3">{e.actor}</td>
                  <td className="py-2 pr-3">
                    {e.words}
                    {e.count > 1 && ` (${e.count} times in this hour)`}
                    <div className="font-mono text-[10px] text-slate-500">{e.action}</div>
                  </td>
                  <td className="py-2 pr-3">{e.target_name ?? e.target_kind ?? ""}</td>
                  <td className={`py-2 pr-3 ${e.result === "done" ? "text-emerald-400" : "text-amber-300"}`}>
                    {e.result}
                    {e.error && ` (${e.error})`}
                  </td>
                  <td className="py-2 text-right text-slate-400">{took(e.duration_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {list === "sent" && sent.data && total > 0 && (
          <table className="w-full text-left text-xs">
            <thead className={head}>
              <tr>
                <th className="py-2 pr-3">Time</th>
                <th className="py-2 pr-3">Service</th>
                <th className="py-2 pr-3">Purpose</th>
                <th className="py-2 pr-3">File names</th>
                <th className="py-2 pr-3">Size</th>
                <th className="py-2 pr-3">Cost</th>
                <th className="py-2">Outcome</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5 text-slate-300">
              {sent.data.items.map((r) => (
                <tr key={r.id}>
                  <td className="py-2 pr-3 text-slate-400">{new Date(r.created_at).toLocaleString()}</td>
                  <td className="py-2 pr-3">{r.service}</td>
                  <td className="py-2 pr-3">{r.purpose}</td>
                  <td className="max-w-md py-2 pr-3">{r.file_names.join(", ")}</td>
                  <td className="py-2 pr-3">{r.size_bytes == null ? "" : formatBytes(r.size_bytes)}</td>
                  <td className="py-2 pr-3">
                    {r.cost_usd == null ? "" : `$${r.cost_usd.toFixed(4)}${r.outcome === "failed" ? " (estimate)" : ""}`}
                  </td>
                  <td className={`py-2 ${r.outcome === "sent" ? "text-emerald-400" : "text-amber-300"}`}>
                    {OUTCOMES[r.outcome] ?? r.outcome}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {total > PAGE && (
        <div className="mt-3 flex items-center gap-3 text-xs text-slate-400">
          <button type="button" disabled={offset === 0} onClick={() => setOffset(offset - PAGE)} className="underline disabled:opacity-40">
            Newer
          </button>
          <span>
            {offset + 1} to {Math.min(offset + PAGE, total)} of {total}
          </span>
          <button type="button" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)} className="underline disabled:opacity-40">
            Older
          </button>
        </div>
      )}
    </div>
  );
}
