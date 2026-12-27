import { PowerOff } from "lucide-react";
import { useModules } from "./useModules";

/** Shown where a switched-off feature would be, with the way to its switch. */
export default function SwitchedOffNotice({ detail }: { detail?: string }) {
  const { openFeatures, paused } = useModules();
  return (
    <div role="status" className="surface-card flex flex-wrap items-center justify-between gap-3 rounded-2xl p-5">
      <div className="flex items-start gap-3">
        <PowerOff className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
        <div>
          <p className="text-sm font-semibold text-white">
            {paused
              ? "The on/off list could not be read, so this feature is paused."
              : "This feature is switched off."}
          </p>
          {detail && <p className="mt-0.5 text-xs text-slate-400">{detail}</p>}
        </div>
      </div>
      {openFeatures && (
        <button
          type="button"
          onClick={openFeatures}
          className="rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/10"
        >
          Open Features
        </button>
      )}
    </div>
  );
}
