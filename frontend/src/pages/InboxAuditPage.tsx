import { useState } from "react";
import PathText from "../components/PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, History, Play, RotateCcw, Trash2, X, Zap } from "lucide-react";
import {
  ActionProposal,
  api,
  AuditLogEntry,
  errorMessage,
  MoveConflictPolicy,
  RuleSimulationReport,
  SmartRule,
} from "../api/client";
import NewRule from "../components/NewRule";
import ActivityPanel from "../components/ActivityPanel";
import MoveSetPanel from "../components/MoveSetPanel";
import { confirmMoveChanged, confirmMoveElsewhere, confirmRollback } from "../components/confirmRollback";
import { useUndo } from "../components/useUndo";
import RulesFile from "../components/RulesFile";
import SwitchedOffNotice from "../components/SwitchedOffNotice";
import { auditTitle, useModules } from "../components/useModules";
import { filesMoved } from "../api/liveEvents";

function confidenceText(p: ActionProposal): string {
  const c = Number(p.payload.confidence);
  return p.payload.confidence != null && Number.isFinite(c) ? ` (${Math.round(c * 100)}%)` : "";
}

/** What the server says happened: an approval does not always mean something was done. */
function decisionNotice(proposal: ActionProposal, result: string): string {
  if (result === "REJECTED") return "Proposal rejected.";
  if (result === "EXECUTED") {
    return proposal.action_type === "LINK"
      ? "Proposal approved. The file is linked."
      : "Proposal approved and executed with SHA-256 verification.";
  }
  const nothing = proposal.action_type === "LINK" ? "Nothing was linked" : "Nothing was moved";
  if (result === "OUT_OF_DATE") {
    return `${nothing}: the file changed or was renamed after this was proposed. Sort it again under "Needs a fresh look".`;
  }
  if (result === "DESTINATION_REFUSED") {
    return `${nothing}: that folder is outside your watched and project folders, is one of the app's own, or now leads somewhere else. Choose another and approve again.`;
  }
  if (result === "NAME_TAKEN") {
    return `${nothing}: a file with that name is already in that folder. Type another name and approve again.`;
  }
  return `${nothing}: this approval could not be carried out. If the file is listed under "Needs a fresh look", sort it again.`;
}

/** Everything an action here can change. */
const times = (count = 0) => `${count} time${count === 1 ? "" : "s"}`;

/** Worth a word only from 3 wrong answers, and when they are a quarter of the judged ones. */
export function oftenWrong({ right_count = 0, wrong_count = 0 }: { right_count?: number; wrong_count?: number }) {
  return wrong_count >= 3 && wrong_count * 4 >= right_count + wrong_count;
}

const CHANGED = ["proposals", "rules", "consent"]; // and what an approved move or an undo changes

/** A list that could not be loaded or refreshed: say so, and never "there is nothing". */
function LoadFailed({
  what,
  query,
  again,
}: {
  what: string;
  query: { isError: boolean; isRefetchError: boolean; error: unknown };
  again: () => unknown;
}) {
  if (!query.isError) return null;
  return (
    <div role="alert" className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-sm text-amber-200">
      {query.isRefetchError ? "Could not refresh" : "Could not load"} {what} ({errorMessage(query.error)}).
      {query.isRefetchError && " What you see may be old."}{" "}
      <button type="button" onClick={() => void again()} className="underline">
        Try again
      </button>
    </div>
  );
}

export default function InboxAuditPage() {
  const client = useQueryClient();
  const [overrideDestinations, setOverrideDestinations] = useState<Record<string, string>>({});
  const [simPolicy, setSimPolicy] = useState<MoveConflictPolicy>("rename_new");
  const [simReport, setSimReport] = useState<RuleSimulationReport | null>(null);
  const [simRunning, setSimRunning] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const modules = useModules();
  const rulesOn = modules.isOn("rules");
  const askRules = modules.ready && rulesOn;
  const sortingOn = modules.isOn("sorting");

  // gcTime 0: nothing from an earlier visit is shown as current.
  const waitingQuery = useQuery({ queryKey: ["proposals", "waiting"], queryFn: () => api.listProposals(), gcTime: 0 });
  const staleQuery = useQuery({ queryKey: ["proposals", "stale"], queryFn: () => api.listStaleProposals(), gcTime: 0 });
  const auditQuery = useQuery({ queryKey: ["inbox", "audit", 50], queryFn: () => api.listAudit(), gcTime: 0 });
  const rulesQuery = useQuery({ queryKey: ["rules", "list"], queryFn: () => api.listRules(), gcTime: 0, enabled: askRules });

  const all = waitingQuery.data ?? [];
  const proposals = all.filter((x) => x.action_type !== "CLOUD_SEND");
  const consent = all.filter((x) => x.action_type === "CLOUD_SEND");
  const stale = staleQuery.data ?? [];
  const auditLogs = auditQuery.data ?? [];
  const rules = rulesQuery.data ?? [];

  // One action at a time, and none on a list that may be old.
  const busy = busyId !== null;
  const { changed, elsewhere, undo } = useUndo();
  const waitingOff = busy || waitingQuery.isRefetchError;

  const reload = () =>
    Promise.allSettled([filesMoved(client), ...CHANGED.map((key) => client.invalidateQueries({ queryKey: [key] }))]);

  /** Run one action, say what the server answered, then load the lists again. */
  const act = async (id: string, fn: () => Promise<string | null>) => {
    setBusyId(id);
    setNotice(null);
    setError(null);
    try {
      setNotice(await fn());
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      await reload(); // also after a failure: a failed move leaves the waiting list
      setBusyId(null);
    }
  };

  const handleDecision = (proposal: ActionProposal, approved: boolean) =>
    act(proposal.id, async () => {
      const editedDest = (overrideDestinations[proposal.id] ?? "").trim();
      const defaultDest = (proposal.payload.destination_path ?? "").trim();
      const override = approved && editedDest && editedDest !== defaultDest ? editedDest : undefined;
      const { result } = await api.decideProposal(proposal.id, approved, override);
      return decisionNotice(proposal, result ?? "");
    });

  const handleSortAgain = (proposal: ActionProposal) =>
    act(proposal.id, async () => {
      await api.sortAgain(proposal.id);
      return "Sorting runs again for this file. You'll see a new proposal if it needs your approval.";
    });

  const handleConsent = (proposal: ActionProposal, approved: boolean, keepFolder: boolean) =>
    act(proposal.id, async () => {
      const { result } = await api.decideProposal(proposal.id, approved, undefined, keepFolder);
      if (result === "OUT_OF_DATE") {
        return "Nothing was sent: the file changed after you were asked. You will be asked again.";
      }
      const waits = sortingOn
        ? ""
        : ` Sorting is ${modules.paused ? "paused" : "switched off"}, so it waits until it is on again.`;
      return approved
        ? `Approved. The picture goes to Claude when sorting runs for this file.${waits}`
        : keepFolder
          ? "Kept on this computer. The whole folder is now local-only."
          : "Kept on this computer. Nothing was sent.";
    });

  // An emptied box would otherwise approve the suggested folder that is no longer shown.
  const emptied = (p: ActionProposal) => p.action_type === "MOVE" && overrideDestinations[p.id]?.trim() === "";

  const linkIds = proposals.filter((p) => p.action_type === "LINK").map((p) => p.id);

  const handleBatch = (ids: string[], approved: boolean) => {
    const question = approved
      ? `Approve ${ids.length} link(s)? Moves are not included.`
      : `Reject all ${ids.length} waiting item(s)?`;
    if (ids.length === 0 || !window.confirm(question)) return;
    void act("batch", async () => {
      const res = await api.decideProposalsBatch(ids, approved);
      const undone = res.skipped.length
        ? ` ${res.skipped.length} could not be ${approved ? "approved" : "rejected"}.`
        : "";
      return approved
        ? `Approved ${res.decided} link(s). Moves are approved one by one.${undone}`
        : `Rejected ${res.decided} item(s).${undone}`;
    });
  };

  const handleRollback = (entry: AuditLogEntry, accept?: string[], place?: string) => {
    const agreed = place ? confirmMoveElsewhere(entry, place, Boolean(accept)) : accept ? confirmMoveChanged(entry) : confirmRollback(entry);
    if (!agreed) return;
    void act(entry.id, async () => {
      await undo(entry, accept, place);
      return "File restored to its original location.";
    });
  };

  const handleToggleRule = (ruleId: string) =>
    act(ruleId, async () => {
      await api.toggleRule(ruleId);
      return null;
    });

  const handleDeleteRule = (rule: SmartRule) => {
    if (!window.confirm(`Delete the rule "${rule.name}"? This cannot be undone.`)) return;
    void act(rule.id, async () => {
      await api.deleteRule(rule.id);
      return "SmartRule removed.";
    });
  };

  const handleRunSimulation = async () => {
    setSimRunning(true);
    setError(null);
    try {
      const report = await api.simulateRules({ conflict_policy: simPolicy, limit: 200 });
      setSimReport(report);
      setNotice(
        `Tried on ${report.evaluated_assets} files: ${report.matched_count} matched. No file was changed.`
      );
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSimRunning(false);
    }
  };

  return (
    <div className="space-y-5">
      {notice && (
        <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-2 text-sm text-emerald-200">
          {notice}
        </div>
      )}
      {error && (
        <div role="alert" className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-2 text-sm text-rose-200">
          {error}
        </div>
      )}
      <LoadFailed what="the approvals" query={waitingQuery} again={reload} />
      <LoadFailed what='the "Needs a fresh look" list' query={staleQuery} again={reload} />

      {stale.length > 0 && (
        <div className="surface-card rounded-2xl p-5">
          <h2 className="font-display text-sm font-bold text-white">
            Needs a fresh look ({stale.length})
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            These were not moved: the file changed or was renamed after it was proposed, the proposal
            expired, or the move could not be carried out (for example, the file was open in another
            program). Sort the file again to get a new proposal.
            {!sortingOn &&
              ` Sorting is ${modules.paused ? "paused" : "switched off"}, so that waits until it is on again.`}
          </p>
          <ul className="mt-3 space-y-2">
            {stale.map((p) => (
              <li key={p.id} className="flex flex-wrap items-center gap-3 text-sm">
                <span className="min-w-0 flex-1 truncate text-white">
                  <PathText value={p.payload.filename ?? p.payload.destination_path ?? "File"} />
                </span>
                <span className="text-xs text-slate-400">
                  {p.status === "OUT_OF_DATE"
                    ? "File changed or renamed"
                    : p.status === "FAILED"
                      ? (p.payload.failed_reason ?? "Could not be moved")
                      : "Expired"}
                </span>
                <button
                  type="button"
                  disabled={busy || staleQuery.isRefetchError || !sortingOn}
                  onClick={() => handleSortAgain(p)}
                  className="rounded-lg border border-white/15 px-3 py-1.5 text-xs text-slate-200 hover:bg-white/10 disabled:opacity-50"
                >
                  Sort again
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {consent.length > 0 && (
        <div className="surface-card rounded-2xl p-5">
          <h2 className="font-display text-sm font-bold text-white">
            Needs your OK: send to Claude? ({consent.length})
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            These images have too little readable text to check for private content. Nothing has been
            sent. If you send one, the picture and its file name go to Claude. Its folder path does not.
          </p>
          <ul className="mt-3 space-y-3">
            {consent.map((p) => (
              <li
                key={p.id}
                className="flex flex-wrap items-center gap-3 rounded-xl border border-white/10 p-3"
              >
                <img
                  src={`/api/assets/${encodeURIComponent(p.asset_id)}/thumbnail`}
                  alt=""
                  loading="lazy"
                  className="h-16 w-16 rounded-lg object-cover"
                />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm text-white"><PathText value={p.payload.filename ?? "Image"} /></p>
                  <p className="text-xs text-slate-400">{p.reason}</p>
                </div>
                <div className="flex flex-wrap gap-2 text-xs">
                  <button
                    type="button"
                    disabled={waitingOff}
                    onClick={() => handleConsent(p, true, false)}
                    className="rounded-lg border border-emerald-400/40 px-3 py-1.5 text-emerald-200 hover:bg-emerald-500/15 disabled:opacity-50"
                  >
                    Send
                  </button>
                  <button
                    type="button"
                    disabled={waitingOff}
                    onClick={() => handleConsent(p, false, false)}
                    className="rounded-lg border border-white/15 px-3 py-1.5 text-slate-200 hover:bg-white/10 disabled:opacity-50"
                  >
                    Keep on this computer
                  </button>
                  <button
                    type="button"
                    disabled={waitingOff}
                    onClick={() => handleConsent(p, false, true)}
                    className="rounded-lg border border-white/15 px-3 py-1.5 text-slate-200 hover:bg-white/10 disabled:opacity-50"
                  >
                    Always keep this folder on this computer
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      <MoveSetPanel
        waiting={proposals.filter((p) => p.action_type === "MOVE").length}
        disabled={waitingOff}
        onChanged={reload}
      />

      {/* Pending LangGraph HITL Proposals */}
      <div className="surface-card rounded-2xl p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-display text-sm font-bold text-white">
            Waiting for your approval{waitingQuery.data ? ` (${proposals.length})` : ""}
          </h2>
          <div className="flex gap-2 text-xs">
            <button
              type="button"
              disabled={waitingOff || linkIds.length === 0}
              onClick={() => handleBatch(linkIds, true)}
              className="rounded-xl bg-emerald-600 px-3 py-1.5 font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
            >
              Approve all links
            </button>
            <button
              type="button"
              disabled={waitingOff || proposals.length === 0}
              onClick={() => handleBatch(proposals.map((p) => p.id), false)}
              className="rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-slate-300 hover:bg-rose-600 hover:text-white disabled:opacity-50"
            >
              Reject all
            </button>
          </div>
        </div>
        {!waitingQuery.data ? (
          <p className="text-sm text-slate-400">{waitingQuery.isError ? "Not loaded." : "Loading…"}</p>
        ) : proposals.length === 0 ? (
          <p className="text-sm text-slate-400">No pending proposals awaiting approval.</p>
        ) : (
          <div className="space-y-2.5">
            {proposals.map((p) => (
              <div
                key={p.id}
                className="surface-inset flex flex-wrap items-center justify-between gap-3 rounded-xl p-3.5 text-xs"
              >
                <div className="flex-1 space-y-1">
                  <span className="rounded-sm bg-violet-500/20 px-2 py-0.5 font-mono text-[11px] font-medium text-violet-300">
                    {p.action_type}
                  </span>
                  <div className="font-mono text-slate-300">From: <PathText value={p.payload.source_path} /></div>
                  {p.action_type === "LINK" ? (
                    <div className="text-emerald-300">
                      Link to {p.payload.target_name}
                      {confidenceText(p)}
                    </div>
                  ) : p.action_type === "MOVE" ? (
                    <label className="block pt-1">
                      <span className="text-emerald-300">
                        {p.payload.target_name
                          ? `Link to ${p.payload.target_name}${confidenceText(p)} and move to:`
                          : "Destination (editable override):"}
                      </span>
                      <input
                        value={overrideDestinations[p.id] ?? p.payload.destination_path ?? ""}
                        onChange={(e) =>
                          setOverrideDestinations((prev) => ({ ...prev, [p.id]: e.target.value }))
                        }
                        className="mt-1 w-full rounded-lg border border-white/10 bg-black/50 px-2.5 py-1 font-mono text-xs text-emerald-200 focus:border-indigo-500 focus:outline-hidden"
                      />
                    </label>
                  ) : (
                    <div className="font-mono text-emerald-300">
                      To: <PathText value={p.payload.destination_path} />
                    </div>
                  )}
                  {p.reason && <div className="text-slate-400">Reason: {p.reason}</div>}
                </div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    disabled={waitingOff || emptied(p)}
                    title={emptied(p) ? "Type a destination first, or Reject" : undefined}
                    onClick={() => handleDecision(p, true)}
                    className="inline-flex items-center gap-1 rounded-xl bg-emerald-600 px-3 py-1.5 font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                  >
                    <Check className="h-3.5 w-3.5" /> Approve
                  </button>
                  <button
                    type="button"
                    disabled={waitingOff}
                    onClick={() => handleDecision(p, false)}
                    className="inline-flex items-center gap-1 rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-slate-300 hover:bg-rose-600 hover:text-white disabled:opacity-50"
                  >
                    <X className="h-3.5 w-3.5" /> Reject
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Smart Rules & Dry-Run Simulation */}
      {!rulesOn && <SwitchedOffNotice detail="Your smart rules are kept, but none is applied and none is learned." />}
      {rulesOn && <LoadFailed what="the rules" query={rulesQuery} again={reload} />}
      {rulesOn && (
      <div className="surface-card rounded-2xl p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <Zap className="h-4 w-4 text-amber-400" /> Smart Rules{rulesQuery.data ? ` (${rules.length})` : ""}
          </h2>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <select
              value={simPolicy}
              onChange={(e) => setSimPolicy(e.target.value as MoveConflictPolicy)}
              className="rounded-xl border border-white/10 bg-black/40 px-2.5 py-1.5 text-xs text-slate-200"
            >
              <option value="rename_new">Conflict: Rename New</option>
              <option value="skip">Conflict: Skip Existing</option>
              <option value="rename_existing">Conflict: Rename Existing</option>
              <option value="quarantine_existing">Conflict: Quarantine Existing</option>
            </select>
            <button
              type="button"
              disabled={simRunning}
              onClick={handleRunSimulation}
              className="inline-flex items-center gap-1.5 rounded-xl bg-linear-to-r/srgb from-violet-600 to-indigo-600 px-3 py-1.5 font-medium text-white hover:from-violet-500 hover:to-indigo-500 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" /> {simRunning ? "Simulating..." : "Try the rules"}
            </button>
          </div>
        </div>

        <NewRule onSaved={reload} />
        <div className="mb-3">
          <RulesFile onAdded={() => void reload()} />
        </div>

        {!rulesQuery.data ? (
          <p className="text-xs text-slate-400">{rulesQuery.isError ? "Not loaded." : "Loading…"}</p>
        ) : rules.length === 0 ? (
          <p className="text-xs text-slate-400">
            No SmartRules yet. File or approve 2+ files from one folder, of the same type and with a word in common in
            their names, and a rule is suggested for you to switch on.
          </p>
        ) : (
          <div className="space-y-2">
            {rules.map((r) => (
              <div
                key={r.id}
                className="surface-inset flex flex-wrap items-center justify-between gap-2 rounded-xl px-3.5 py-2.5 text-xs"
              >
                <div>
                  <div className="flex items-center gap-2 font-medium text-white">
                    <span>{r.name}</span>
                    <span className="rounded-sm bg-white/6 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                      {r.hit_count} hits
                    </span>
                    {r.created_from_feedback && !r.enabled && r.hit_count === 0 && r.keyword_any.length > 0 && (
                      <span className="rounded-sm bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                        Suggested
                      </span>
                    )}
                    {r.created_from_feedback && (
                      <span className="rounded-sm bg-teal-500/15 px-1.5 py-0.5 font-mono text-[10px] text-teal-300">
                        Learned
                      </span>
                    )}
                  </div>
                  <div className="font-mono text-[11px] text-slate-400">
                    {r.path_prefix || "*"} · {r.filename_glob || `*${r.ext || ".*"}`}
                    {r.created_from_feedback && r.keyword_any.length > 0
                      ? ` · name has ${r.keyword_any.map((w) => `"${w}"`).join(" + ")}`
                      : ""}
                    {r.auto_move_folder ? ` -> ${r.auto_move_folder}` : ""}
                  </div>
                  {!!(r.right_count || r.wrong_count) && (
                    <div className="text-[11px] text-slate-400">
                      Right {times(r.right_count)}, wrong {times(r.wrong_count)}.
                      {oftenWrong(r) && (
                        <span className="text-rose-300">
                          {" "}
                          {r.enabled ? "Switch it off or delete it" : "Delete it"} if it keeps happening.
                        </span>
                      )}
                    </div>
                  )}
                  {r.check_pending && !r.enabled && (
                    <div className="text-[11px] text-amber-300">
                      Still checking it against your files. It can be switched on after that.
                    </div>
                  )}
                  {r.checked_at && (
                    <div className="text-[11px] text-slate-400">
                      Matches {r.matched_files} file{r.matched_files === 1 ? "" : "s"}, {r.filed_there} already filed there
                      and none filed elsewhere then. Counted {new Date(r.checked_at).toLocaleString()}.
                    </div>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={busy || rulesQuery.isRefetchError || (r.check_pending && !r.enabled)}
                    onClick={() => handleToggleRule(r.id)}
                    className={`rounded-lg px-2.5 py-1 font-mono text-[11px] ${
                      r.enabled
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {r.enabled ? "Enabled" : r.created_from_feedback && r.hit_count === 0 ? "Switch on" : "Disabled"}
                  </button>
                  <button
                    type="button"
                    disabled={busy || rulesQuery.isRefetchError}
                    onClick={() => handleDeleteRule(r)}
                    className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-1.5 text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
                    aria-label={`Delete rule ${r.name}`}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        {simReport && (
          <div className="mt-4 rounded-xl border border-indigo-400/25 bg-black/35 p-3 text-xs">
            <div className="mb-2 flex items-center justify-between font-mono text-[11px] text-indigo-300">
              <span>
                TRIAL RESULT: {simReport.matched_count} / {simReport.evaluated_assets} matched (policy:{" "}
                {simReport.conflict_policy})
              </span>
              <button
                type="button"
                onClick={() => setSimReport(null)}
                className="text-slate-400 hover:text-white"
              >
                Clear
              </button>
            </div>
            {simReport.matches.length === 0 ? (
              <div className="text-slate-400">No tracked files matched current rules.</div>
            ) : (
              <div className="max-h-48 space-y-1.5 overflow-y-auto scrollbar-thin">
                {simReport.matches.map((m) => (
                  <div key={`${m.rule_id}-${m.asset_id}`} className="flex flex-wrap justify-between gap-2 border-b border-white/5 pb-1.5">
                    <div>
                      <span className="font-medium text-white"><PathText value={m.filename} /></span>{" "}
                      <span className="text-slate-400">via {m.rule_name}</span>
                      {m.proposed_move_destination && (
                        <div className="font-mono text-[10px] text-slate-400">
                          -&gt; <PathText value={m.resolved_destination || m.proposed_move_destination} />
                        </div>
                      )}
                    </div>
                    <span
                      className={`h-fit rounded px-1.5 py-0.5 font-mono text-[10px] ${
                        m.has_conflict
                          ? "bg-amber-500/20 text-amber-300"
                          : "bg-emerald-500/15 text-emerald-300"
                      }`}
                    >
                      {m.conflict_resolution}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
      )}

      {/* Immutable Audit Ledger */}
      <div className="surface-card rounded-2xl p-5">
        <h2 className="mb-3 flex items-center gap-2 font-display text-sm font-bold text-white">
          <History className="h-4 w-4 text-sky-400" /> Record of file moves
        </h2>
        <LoadFailed what="the audit log" query={auditQuery} again={reload} />
        {!auditQuery.data && !auditQuery.isError && <p className="text-xs text-slate-400">Loading…</p>}
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-white/8 font-mono text-[11px] uppercase text-slate-400">
              <tr>
                <th className="py-2 pr-3">Action</th>
                <th className="py-2 pr-3">Source -&gt; Destination</th>
                <th className="py-2 pr-3">Content checked</th>
                <th className="py-2 text-right">Recovery</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {auditLogs.map((log) => (
                <tr key={log.id} className="hover:bg-white/2">
                  <td className="py-2.5 pr-3 font-mono font-medium text-slate-200">
                    {auditTitle(log)}
                  </td>
                  <td className="py-2.5 pr-3 font-mono text-[11px] text-slate-400">
                    <div className="max-w-lg truncate"><PathText value={log.source_path} /></div>
                    {(log.source_path || log.dest_path) && (
                      <div className="max-w-lg truncate text-slate-300">-&gt; <PathText value={log.dest_path} /></div>
                    )}
                  </td>
                  <td className="py-2.5 pr-3">
                    {log.sha256_before && log.sha256_before === log.sha256_after ? (
                      <span className="text-emerald-400">Matched</span>
                    ) : (
                      <span className="text-slate-500">N/A</span>
                    )}
                  </td>
                  <td className="py-2.5 text-right">
                    {log.reversible && !log.reverted_at ? (
                      <button
                        type="button"
                        disabled={busy || auditQuery.isRefetchError}
                        onClick={() => handleRollback(log)}
                        className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-amber-300 hover:bg-white/10 disabled:opacity-50"
                      >
                        <RotateCcw className="h-3 w-3" /> Undo
                      </button>
                    ) : log.reverted_at ? (
                      <span className="text-slate-500">Restored</span>
                    ) : (
                      <span className="text-slate-600">—</span>
                    )}
                    {!log.reverted_at && changed[log.id] && !elsewhere[log.id] && (
                      <button
                        type="button"
                        disabled={busy || auditQuery.isRefetchError}
                        onClick={() => handleRollback(log, changed[log.id])}
                        className="mt-1 block w-full rounded-lg border border-white/10 px-2.5 py-1 text-amber-300 hover:bg-white/10 disabled:opacity-50"
                      >
                        Move the current version back
                      </button>
                    )}
                    {!log.reverted_at && elsewhere[log.id] && (
                      <div className="mt-1 text-amber-300">
                        Now at <span><PathText value={elsewhere[log.id]} /></span>
                        <button
                          type="button"
                          disabled={busy || auditQuery.isRefetchError}
                          onClick={() => handleRollback(log, changed[log.id], elsewhere[log.id])}
                          className="mt-1 block w-full rounded-lg border border-white/10 px-2.5 py-1 hover:bg-white/10 disabled:opacity-50"
                        >
                          Move it back from there
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <ActivityPanel />
    </div>
  );
}
