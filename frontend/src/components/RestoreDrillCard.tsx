import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { api, DrillStatus, errorMessage } from "../api/client";

const date = (iso: string) => new Date(iso).toLocaleDateString();

function lastResult(result: NonNullable<DrillStatus["result"]>): string {
  const when = new Date(result.tested_at).toLocaleString();
  if (result.passed) return `${when} · Passed: ${result.files.good ?? 0} files came back as they were.`;
  return `${when} · ${result.damaged ? "Damage found" : "Not passed"}. ${result.reason ?? ""}`;
}

/** The weekly test that takes files back out of the backup and compares them. */
export default function RestoreDrillCard({ scheduled, onRan }: { scheduled: boolean; onRan: () => void }) {
  const query = useQuery({ queryKey: ["backups", "drill"], queryFn: () => api.restoreDrill(), gcTime: 0 });
  const drill = query.data;
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const act = async (fn: () => Promise<string | null>) => {
    setBusy(true);
    setNotice(null);
    try {
      setNotice(await fn());
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      await query.refetch();
      setBusy(false);
    }
  };

  const testNow = () =>
    act(async () => {
      const run = await api.runRestoreDrill();
      onRan();
      return run.passed ? "The restore test passed." : run.message;
    });

  return (
    <div className="surface-card space-y-1.5 rounded-2xl p-4 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-display text-sm font-bold text-white">Weekly restore test of your files</h3>
        <div className="flex gap-2">
          {scheduled && (
            <button
              type="button"
              disabled={busy || !drill}
              onClick={() =>
                drill &&
                act(async () => {
                  await api.setRestoreDrill(!drill.enabled);
                  return null;
                })
              }
              className="rounded-md bg-white/6 px-2 py-1 font-mono text-[10px] font-bold text-slate-300 disabled:opacity-50"
            >
              {!drill ? "…" : drill.enabled ? "WEEKLY: ON" : "WEEKLY: OFF"}
            </button>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={testNow}
            className="rounded-lg border border-sky-400/30 bg-sky-500/10 px-2.5 py-1 font-medium text-sky-200 hover:bg-sky-500/20 disabled:opacity-50"
          >
            {busy ? "Working…" : "Test now"}
          </button>
        </div>
      </div>
      <p className="text-slate-400">
        Takes a few files and the database copy back out of the newest backup and compares them. It never runs
        on battery and changes nothing.
      </p>
      {notice && <div className="text-indigo-200">{notice}</div>}
      {query.isError && <div className="text-amber-300">Could not load ({errorMessage(query.error)}).</div>}
      {drill?.stuck && drill.waiting_since && (
        <div role="alert" className="text-rose-300">
          This test has not been possible since {date(drill.waiting_since)}. Treat your backup as not verified.
        </div>
      )}
      {drill?.could_not && (
        <div className="text-amber-300">
          Could not be done on {date(drill.could_not.at)}: {drill.could_not.why}
        </div>
      )}
      {drill?.left_over && <div className="text-rose-300">{drill.left_over}</div>}
      {drill && (
        <div className={drill.result?.passed ? "text-emerald-300" : "text-amber-300"}>
          {drill.result ? lastResult(drill.result) : "No result yet."}
        </div>
      )}
      {(drill?.result?.damaged_names.length ?? 0) > 0 && (
        <ul className="break-all font-mono text-[11px] text-rose-300">
          {drill?.result?.damaged_names.map((name) => <li key={name}>{name}</li>)}
        </ul>
      )}
    </div>
  );
}
