import React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Cpu, MemoryStick, Monitor, RefreshCw, X } from "lucide-react";
import { api, ModuleLevel, SystemCheckReport } from "../api/client";
import { healthQuery } from "../api/queries";
import AddonInstallButton from "../components/AddonInstallButton";
import DiagnosticsCard from "../components/DiagnosticsCard";
import GpuModelsNotice from "../components/GpuModelsNotice";
import UpdateCard from "../components/UpdateCard";

const LEVEL_STYLE: Record<ModuleLevel, [string, string]> = {
  full: ["Full", "bg-emerald-500/15 text-emerald-300 border-emerald-400/30"],
  reduced: ["Reduced", "bg-amber-500/15 text-amber-300 border-amber-400/30"],
  off: ["Off", "bg-slate-500/15 text-slate-300 border-slate-400/30"],
};

/** Every query for this screen starts with the "system" group (api/liveEvents.ts). */
const REPORT = ["system", "check"] as const;

/** What this computer can run, and the level each module works at. */
export default function SystemCheckPage() {
  const queryClient = useQueryClient();
  const check = useQuery({ queryKey: REPORT, queryFn: () => api.systemCheck(false) });
  const computer = useQuery(healthQuery).data?.computer;
  // "Check again" makes the computer be looked at afresh; its answer replaces the one on screen.
  const recheck = useMutation({
    mutationFn: () => api.systemCheck(true),
    onSuccess: async (fresh) => {
      await queryClient.cancelQueries({ queryKey: REPORT }); // an older answer must not come after
      queryClient.setQueryData(REPORT, fresh);
    },
  });

  const report: SystemCheckReport | undefined = check.data;
  const busy = check.isFetching || recheck.isPending;
  const failedLast = recheck.isError && recheck.submittedAt > check.dataUpdatedAt;
  const failure = failedLast ? recheck.error : check.error;
  const error = !busy && failure ? String(failure) : null;

  const counts = report
    ? (["full", "reduced", "off"] as ModuleLevel[]).map(
        (level) => [level, report.modules.filter((m) => m.level === level).length] as const
      )
    : [];

  return (
    <div className="space-y-4">
      <UpdateCard />
      <DiagnosticsCard />

      <div className="surface-card rounded-2xl p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-display text-sm font-bold text-white">
            This computer{computer ? `: ${computer}` : ""}
          </h2>
          <div className="flex items-center gap-3 text-xs text-slate-400">
            {report && <span>Checked {new Date(report.checked_at).toLocaleTimeString()}</span>}
            <button
              type="button"
              disabled={busy}
              onClick={() => recheck.mutate()}
              className="flex items-center gap-2 rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 font-medium text-slate-200 hover:bg-white/8 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} />
              {busy ? "Checking..." : "Check again"}
            </button>
          </div>
        </div>
        {error && <p className="text-sm text-rose-300">{error}</p>}
        {!report && !error && <p className="text-sm text-slate-400">Checking this computer...</p>}
        {report && (
          <>
            <div className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-3">
              <div className="flex items-center gap-2 text-slate-300">
                <Monitor className="h-4 w-4 text-sky-400" /> {report.computer.os}
              </div>
              <div className="flex items-center gap-2 text-slate-300">
                <Cpu className="h-4 w-4 text-emerald-400" /> {report.computer.cpu_threads} processor threads
              </div>
              <div className="flex items-center gap-2 text-slate-300">
                <MemoryStick className="h-4 w-4 text-violet-400" /> {report.computer.ram_gb} GB memory
              </div>
            </div>
            <p className="mt-3 text-xs text-slate-400">Graphics: {report.computer.graphics_note}</p>
            {report.computer.gpu_addon_recommended && (
              <div className="mt-2 rounded-xl border border-sky-400/25 bg-sky-500/10 px-3 py-2 text-xs text-sky-200">
                <div>
                  An NVIDIA graphics card was detected without CUDA acceleration. Install the optional GPU add-on to
                  unlock local VRAM embeddings, Docling OCR, and faster Whisper transcription.
                </div>
                <AddonInstallButton addon="gpu" onInstalled={() => recheck.mutate()} />
              </div>
            )}
            {!report.computer.gpu_addon_recommended && <GpuModelsNotice onInstalled={() => recheck.mutate()} />}
            <p className="mt-1 text-xs text-slate-400">
              Downloaded AI models:{" "}
              {report.models.size_mb > 0 ? `${report.models.size_mb.toLocaleString()} MB` : "none yet"}, kept in the app
              folder <code className="text-slate-300">{report.models.folder}</code>
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              {counts.map(([level, n]) => (
                <span key={level} className={`rounded-full border px-2.5 py-0.5 text-xs ${LEVEL_STYLE[level][1]}`}>
                  {n} {LEVEL_STYLE[level][0]}
                </span>
              ))}
            </div>
          </>
        )}
      </div>

      {report && (
        <div className="surface-card rounded-2xl p-5">
          <h2 className="mb-3 font-display text-sm font-bold text-white">Modules</h2>
          <ul className="divide-y divide-white/6">
            {report.modules.map((m) => (
              <li key={m.key} className="py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold text-white">{m.name}</span>
                  <span className={`rounded-full border px-2 py-0.5 text-[11px] ${LEVEL_STYLE[m.level][1]}`}>
                    {LEVEL_STYLE[m.level][0]}
                  </span>
                </div>
                <p className="mt-1 text-xs text-slate-300">{m.now}</p>
                {m.key === "reading" && report.waiting_to_read > 0 && (
                  <p className="mt-1 text-xs text-amber-300">
                    {report.waiting_to_read} scan(s) and photo(s) are waiting to be read.
                  </p>
                )}
                {m.key === "search" && report.search_index.model && report.search_index.ready < report.search_index.total && (
                  <p className="mt-1 text-xs text-amber-300">
                    {report.search_index.ready} of {report.search_index.total} files are searchable by meaning; the
                    rest are being prepared in the background.
                  </p>
                )}
                {m.key === "media" && report.waiting_to_transcribe > 0 && (
                  <p className="mt-1 text-xs text-amber-300">
                    {report.waiting_to_transcribe} audio and video file(s) are waiting to be transcribed.
                  </p>
                )}
                {m.why && <p className="mt-1 text-xs text-slate-400">Why: {m.why}</p>}
                {m.improve.length > 0 && (
                  <ul className="mt-1 list-disc pl-5 text-xs text-sky-300">
                    {m.improve.map((step) => (
                      <li key={step}>{step}</li>
                    ))}
                  </ul>
                )}
                {m.addon && <AddonInstallButton addon={m.addon} onInstalled={() => recheck.mutate()} />}
              </li>
            ))}
          </ul>
        </div>
      )}

      {report && (
        <div className="surface-card rounded-2xl p-5">
          <h2 className="mb-3 font-display text-sm font-bold text-white">Add-ons, programs and keys</h2>
          <div className="grid grid-cols-1 gap-1.5 text-xs sm:grid-cols-2">
            {report.found.map((item) => (
              <div key={item.label} className="flex items-center gap-2 text-slate-300">
                {item.found ? (
                  <Check className="h-3.5 w-3.5 text-emerald-400" aria-label="found" />
                ) : (
                  <X className="h-3.5 w-3.5 text-slate-500" aria-label="not found" />
                )}
                {item.label}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
