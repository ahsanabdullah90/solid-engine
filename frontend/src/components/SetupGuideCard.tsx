import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Sparkles, X } from "lucide-react";
import { api, AppTab } from "../api/client";
import AddonInstallButton from "./AddonInstallButton";

const DISMISSED_KEY = "solid_engine_setup_dismissed";
const REPORT = ["system", "check"] as const;

function readDismissed(): boolean {
  try {
    return window.sessionStorage.getItem(DISMISSED_KEY) === "1";
  } catch {
    return false;
  }
}

/** Hardware-aware setup prompt surfaced on Command Center when optional steps fit this PC. */
export default function SetupGuideCard({ onNavigate }: { onNavigate?: (tab: AppTab) => void }) {
  const client = useQueryClient();
  const [dismissed, setDismissed] = useState<boolean>(readDismissed);
  // The same question as the System Check screen. A card of advice: nothing is shown if it fails.
  const report = useQuery({
    queryKey: REPORT,
    queryFn: () => api.systemCheck(false),
    enabled: !dismissed,
    gcTime: 0,
  }).data;

  const checkAgain = async () => {
    await client.cancelQueries({ queryKey: REPORT }); // an older answer must not come after
    await client.fetchQuery({ queryKey: REPORT, queryFn: () => api.systemCheck(true), staleTime: 0, gcTime: 0 });
  };

  const dismiss = () => {
    setDismissed(true);
    try {
      window.sessionStorage.setItem(DISMISSED_KEY, "1");
    } catch {
      // Ignore storage errors in restricted contexts.
    }
  };

  const recommendations = report?.recommendations ?? [];
  if (dismissed || !report || recommendations.length === 0) return null;

  const hardwareSummary = `${report.computer.os} · ${report.computer.ram_gb} GB RAM · ${
    report.computer.graphics || "Processor only"
  }`;

  return (
    <section
      aria-label="Recommended setup for this PC"
      className="surface-card rounded-2xl border border-indigo-400/25 bg-indigo-500/6 p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <Sparkles className="h-4 w-4 text-indigo-300" />
            Recommended Setup for This PC
          </h2>
          <p className="mt-0.5 font-mono text-[11px] text-slate-400">{hardwareSummary}</p>
        </div>
        <button
          type="button"
          onClick={dismiss}
          aria-label="Dismiss setup guide"
          className="rounded-lg p-1 text-slate-400 hover:bg-white/10 hover:text-white"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <ul className="mt-3 space-y-2.5">
        {recommendations.map((rec) => (
          <li
            key={rec.id}
            className="surface-inset flex flex-col gap-2 rounded-xl p-3 sm:flex-row sm:items-center sm:justify-between"
          >
            <div className="min-w-0">
              <div className="text-xs font-semibold text-white">{rec.title}</div>
              <p className="mt-0.5 text-xs text-slate-400">{rec.detail}</p>
              {rec.addon && <AddonInstallButton addon={rec.addon} onInstalled={() => void checkAgain().catch(() => undefined)} />}
            </div>
            {!rec.addon && rec.tab && onNavigate && (
              <button
                type="button"
                onClick={() => onNavigate(rec.tab!)}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/10"
              >
                {rec.tab === "backups"
                  ? "Choose backup folder"
                  : rec.tab === "gpu"
                    ? "Configure API keys"
                    : "Open System Check"}
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
