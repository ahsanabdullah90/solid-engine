import React, { useCallback, useEffect, useState } from "react";
import { ArrowRight, Sparkles, X } from "lucide-react";
import { api, AppTab, SystemCheckReport } from "../api/client";
import AddonInstallButton from "./AddonInstallButton";

const DISMISSED_KEY = "solid_engine_setup_dismissed";

function readDismissed(): boolean {
  try {
    return window.sessionStorage.getItem(DISMISSED_KEY) === "1";
  } catch {
    return false;
  }
}

/** Hardware-aware setup prompt surfaced on Command Center when optional steps fit this PC. */
export default function SetupGuideCard({ onNavigate }: { onNavigate?: (tab: AppTab) => void }) {
  const [report, setReport] = useState<SystemCheckReport | null>(null);
  const [dismissed, setDismissed] = useState<boolean>(readDismissed);

  const load = useCallback(async (refresh = false) => {
    try {
      setReport(await api.systemCheck(refresh));
    } catch {
      // Backend offline or unavailable; Command Center already surfaces offline/incident state.
    }
  }, []);

  useEffect(() => {
    if (!dismissed) void load(false);
  }, [dismissed, load]);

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
      className="surface-card rounded-2xl border border-indigo-400/25 bg-indigo-500/[0.06] p-4"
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
              {rec.addon && <AddonInstallButton addon={rec.addon} onInstalled={() => void load(true)} />}
            </div>
            {!rec.addon && rec.tab && onNavigate && (
              <button
                type="button"
                onClick={() => onNavigate(rec.tab!)}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.05] px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/[0.1]"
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
