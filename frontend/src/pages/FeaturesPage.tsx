import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { errorMessage } from "../api/client";
import { ModuleState, MODULES_KEY, switchModule, useModules } from "../components/useModules";

/** What stops and what stays when a feature is off, and which ones ask before going off. */
const ABOUT: Record<string, { off: string; ask?: boolean }> = {
  duplicates: {
    off: "Files are not compared for duplicates. Groups already found are kept, and files added meanwhile are compared when it is on again.",
  },
  sorting: {
    off: "New files are not sorted or moved. Waiting approvals can still be approved or refused, and files are sorted when it is on again.",
  },
  rules: { off: "Your rules are not applied and nothing new is learned. The rules are kept." },
  vault: {
    off: "No more files can be sealed and the vault locks. Sealed files stay sealed, and you can still unlock and open them.",
    ask: true,
  },
  backups: {
    off: "No new backups or backup checks are made, on schedule or by hand. Existing backups are kept and can still be tested.",
    ask: true,
  },
  "cloud-storage": {
    off: "Nothing is compared, uploaded or offloaded to your cloud drive. Files there stay, and an offloaded file cannot be purged meanwhile.",
  },
  "expiry-dates": {
    off: "No expiry dates are looked for and no reminders are sent. Dates already found are kept, and files added meanwhile are checked when it is on again.",
    ask: true,
  },
  search: { off: "You cannot search your files. The search index is still kept up to date.", ask: true },
  chat: { off: "You cannot ask questions about your projects. Nothing else changes." },
  timeline: { off: "The timeline, weekly digest and project health are hidden. Nothing is deleted." },
};

interface Pending {
  module: ModuleState;
  on: boolean;
  others: ModuleState[];
}

export default function FeaturesPage() {
  const { list, ready } = useModules();
  const queryClient = useQueryClient();
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const apply = async ({ module, on, others }: Pending) => {
    setBusy(true);
    setError(null);
    try {
      queryClient.setQueryData(MODULES_KEY, await switchModule(module.key, on, others.length > 0));
    } catch (err) {
      setError(errorMessage(err));
      await queryClient.invalidateQueries({ queryKey: MODULES_KEY });
    } finally {
      setBusy(false);
      setPending(null);
    }
  };

  const toggle = (module: ModuleState) => {
    if (!list) return;
    const on = !module.on;
    const others = list.modules.filter((other) =>
      on ? module.needs.includes(other.key) && !other.on : other.needs.includes(module.key) && other.on
    );
    const change = { module, on, others };
    if (others.length > 0 || (!on && ABOUT[module.key]?.ask)) setPending(change);
    else void apply(change);
  };

  if (!list) {
    return (
      <p className="text-sm text-slate-400">
        {ready ? "The list of features could not be loaded. Is Solid Engine running?" : "Loading…"}
      </p>
    );
  }

  return (
    <div className="space-y-3">
      {!list.readable && (
        <div role="alert" className="flex items-start gap-2.5 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span>
            The on/off list could not be read, so everything on this page is paused. Switching one feature on writes a
            new list with only that one on.
          </span>
        </div>
      )}
      <p className="text-xs text-slate-400">
        The file catalogue, safe moving, quarantine, privacy check, spending limit and approvals are always on.
      </p>
      {error && <p role="alert" className="text-xs text-rose-300">{error}</p>}

      {list.modules.map((module) => (
        <div key={module.key} className="surface-card rounded-2xl p-4">
          <div className="flex items-start justify-between gap-4">
            <div>
              <h2 className="text-sm font-semibold text-white">{module.name}</h2>
              <p className="mt-1 text-xs text-slate-400">
                <span className="text-slate-300">When off:</span> {ABOUT[module.key]?.off}
              </p>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={module.on}
              aria-label={module.name}
              disabled={busy}
              onClick={() => toggle(module)}
              className={`shrink-0 rounded-full border px-3 py-1 font-mono text-[11px] font-semibold disabled:opacity-50 ${
                module.on
                  ? "border-emerald-400/40 bg-emerald-500/20 text-emerald-200"
                  : "border-white/10 bg-white/5 text-slate-400"
              }`}
            >
              {module.on ? "On" : "Off"}
            </button>
          </div>

          {pending?.module.key === module.key && (
            <div role="group" aria-label="Confirm" className="mt-3 rounded-xl border border-amber-400/30 bg-amber-500/10 p-3 text-xs text-amber-100">
              <p>
                {pending.others.length > 0 &&
                  (pending.on
                    ? `${module.name} needs ${names(pending.others)}, so ${names(pending.others)} is switched on too. `
                    : `${names(pending.others)} needs ${module.name}, so ${names(pending.others)} is switched off too. `)}
                {!pending.on && ABOUT[module.key]?.off}
              </p>
              <div className="mt-2 flex gap-2">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void apply(pending)}
                  className="rounded-lg bg-amber-500/30 px-3 py-1 font-semibold text-white hover:bg-amber-500/40 disabled:opacity-50"
                >
                  {pending.on ? "Switch on" : "Switch off"}
                  {pending.others.length > 0 ? " both" : ""}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setPending(null)}
                  className="rounded-lg border border-white/10 px-3 py-1 text-slate-200 hover:bg-white/10"
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

const names = (modules: ModuleState[]) => modules.map((m) => m.name).join(" and ");
