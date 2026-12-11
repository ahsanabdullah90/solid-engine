import { useCallback, useEffect, useState } from "react";
import { Cpu, DollarSign, Lock, Pause, Play, Power, PowerOff, RefreshCw } from "lucide-react";
import {
  api,
  errorMessage,
  GpuJobsReport,
  GpuStatus,
  RuntimeSettings,
  UsageBreakdown,
  VlmStatus,
  WatchedRoot,
} from "../api/client";

const IDLE_CHOICES = [60, 90, 180];
const CAP_CHOICES = [1, 2, 5];

function shortTime(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "—";
}

export default function GpuPipelinePage() {
  const [gpu, setGpu] = useState<GpuStatus | null>(null);
  const [vlm, setVlm] = useState<VlmStatus | null>(null);
  const [jobs, setJobs] = useState<GpuJobsReport | null>(null);
  const [settings, setSettings] = useState<RuntimeSettings | null>(null);
  const [usage, setUsage] = useState<UsageBreakdown | null>(null);
  const [roots, setRoots] = useState<WatchedRoot[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    // Each panel updates as soon as its own call returns; a slow Redis/Ollama never blocks the rest.
    const ignore = () => undefined;
    await Promise.allSettled([
      api.gpuStatus().then(setGpu, ignore),
      api.vlmStatus().then(setVlm, ignore),
      api.gpuJobs().then(setJobs, ignore),
      api.runtimeSettings().then(setSettings, ignore),
      api.usageBreakdown().then(setUsage, ignore),
      api.listRoots().then(setRoots, ignore),
    ]);
  }, []);

  useEffect(() => {
    load();
    const t = window.setInterval(load, 10000);
    return () => window.clearInterval(t);
  }, [load]);

  const act = async (label: string, fn: () => Promise<string | void>) => {
    setBusy(label);
    setNotice(null);
    try {
      const msg = await fn();
      if (msg) setNotice(msg);
      await load();
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const totalMb = gpu && gpu.vram_total_mb > 0 ? gpu.vram_total_mb : 8192;
  const usedMb = gpu?.vram_used_mb ?? 0;
  const vlmMb = Math.min(usedMb, Math.round((vlm?.size_vram_bytes ?? 0) / 1024 ** 2));
  const otherMb = Math.max(0, usedMb - vlmMb);
  const pctOf = (mb: number) => `${Math.min(100, (mb / totalMb) * 100)}%`;

  const idle = settings?.gpu_idle_unload_seconds;
  const cap = settings?.daily_api_spend_cap_usd;
  const spend = usage?.today_spend_usd ?? 0;
  const capValue = usage?.daily_cap_usd ?? cap?.value ?? 0;
  const spendPct = capValue > 0 ? Math.min(100, Math.round((spend / capValue) * 100)) : 0;
  const localOnlyRoots = roots.filter((r) => r.local_only);

  const btn =
    "rounded-lg border px-2.5 py-1 font-mono text-[11px] font-semibold transition disabled:opacity-50";

  return (
    <div className="space-y-4">
      {notice && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">{notice}</div>
      )}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        {/* VRAM + VLM */}
        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
              <Cpu className="h-4 w-4 text-emerald-400" /> {gpu?.device_name || "GPU"} VRAM
            </h3>
            <span className="font-mono text-[11px] text-slate-400 tabular-nums">
              {(usedMb / 1024).toFixed(1)} / {(totalMb / 1024).toFixed(1)} GB
            </span>
          </div>
          <div className="mt-3 flex h-3 w-full overflow-hidden rounded-full bg-slate-900 ring-1 ring-white/5">
            <div className="h-full bg-teal-400" style={{ width: pctOf(otherMb) }} title="Embeddings & other" />
            <div className="h-full bg-violet-500" style={{ width: pctOf(vlmMb) }} title="Vision model" />
          </div>
          <div className="mt-1.5 flex flex-wrap gap-3 font-mono text-[10px] text-slate-400">
            <span><span className="mr-1 inline-block h-2 w-2 rounded-sm bg-teal-400" />Warm (embeddings) {(otherMb / 1024).toFixed(1)} GB</span>
            <span><span className="mr-1 inline-block h-2 w-2 rounded-sm bg-violet-500" />Heavy (VLM) {(vlmMb / 1024).toFixed(1)} GB</span>
          </div>

          <div className="surface-inset mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl p-3 text-xs">
            <div>
              <div className="font-mono text-white">{vlm?.model ?? "local VLM"}</div>
              <div className="font-mono text-[10px] text-slate-400">
                {!vlm
                  ? "checking…"
                  : !vlm.reachable
                    ? "Ollama is not reachable"
                    : vlm.loaded
                      ? `Loaded · unloads ${shortTime(vlm.expires_at)}`
                      : "Not loaded"}
              </div>
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={busy !== null || !vlm?.reachable || vlm.loaded}
                onClick={() => act("load", async () => (await api.loadVlm()).loaded ? "Vision model loaded." : "Load requested.")}
                className={`${btn} flex items-center gap-1 border-emerald-400/30 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20`}
              >
                <Power className="h-3 w-3" /> {busy === "load" ? "Loading…" : "Load"}
              </button>
              <button
                type="button"
                disabled={busy !== null || !vlm?.loaded}
                onClick={() =>
                  act("evict", async () => {
                    await api.evictVlm();
                    return "Vision model unloaded from VRAM.";
                  })
                }
                className={`${btn} flex items-center gap-1 border-rose-400/30 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20`}
              >
                <PowerOff className="h-3 w-3" /> Evict
              </button>
            </div>
          </div>

          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="text-slate-400">Unload idle models after</span>
            <div className="flex gap-1.5">
              {IDLE_CHOICES.map((s) => (
                <button
                  key={s}
                  type="button"
                  disabled={busy !== null}
                  onClick={() =>
                    act("idle", async () => {
                      await api.updateRuntimeSettings({ gpu_idle_unload_seconds: s });
                      return `Idle models now unload after ${s}s.`;
                    })
                  }
                  className={`${btn} ${
                    idle?.value === s
                      ? "border-indigo-400/60 bg-indigo-500/25 text-white"
                      : "border-white/10 bg-white/[0.03] text-slate-300 hover:bg-white/[0.08]"
                  }`}
                >
                  {s}s
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* Spend guard */}
        <div className="surface-card rounded-2xl p-4">
          <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <DollarSign className="h-4 w-4 text-violet-400" /> Daily Spend Guard
          </h3>
          <div className="mt-3 flex items-end justify-between">
            <div className="font-display text-2xl font-extrabold text-white tabular-nums">
              ${spend.toFixed(2)} <span className="text-xs font-medium text-slate-400">of ${capValue.toFixed(2)} today</span>
            </div>
            <div className="flex gap-1.5">
              {CAP_CHOICES.map((c) => (
                <button
                  key={c}
                  type="button"
                  disabled={busy !== null}
                  onClick={() =>
                    act("cap", async () => {
                      await api.updateRuntimeSettings({ daily_api_spend_cap_usd: c });
                      return `Daily cloud AI cap set to $${c}.`;
                    })
                  }
                  className={`${btn} ${
                    cap?.value === c
                      ? "border-violet-400/60 bg-violet-500/25 text-white"
                      : "border-white/10 bg-white/[0.03] text-slate-300 hover:bg-white/[0.08]"
                  }`}
                >
                  ${c}
                </button>
              ))}
            </div>
          </div>
          <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-900">
            <div className="h-full bg-gradient-to-r from-violet-500 to-teal-400" style={{ width: `${spendPct}%` }} />
          </div>
          {cap?.overridden && (
            <button
              type="button"
              disabled={busy !== null}
              onClick={() =>
                act("cap", async () => {
                  await api.updateRuntimeSettings({ daily_api_spend_cap_usd: null });
                  return "Cap reset to the .env default.";
                })
              }
              className="mt-1 text-[10px] text-slate-400 underline hover:text-white"
            >
              Reset to default (${cap.default.toFixed(2)})
            </button>
          )}
          <div className="mt-3 space-y-1.5 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-300">Smart Rules (local, free)</span>
              <span className="font-mono text-slate-400 tabular-nums">$0.00 · {usage?.smart_rule_hits_total ?? 0} hits</span>
            </div>
            {(usage?.providers ?? []).map((p) => (
              <div key={p.provider} className="flex justify-between">
                <span className="capitalize text-slate-300">{p.provider}</span>
                <span className="font-mono text-slate-400 tabular-nums">
                  ${p.cost_usd.toFixed(3)} · {p.calls} calls
                </span>
              </div>
            ))}
            {usage && usage.providers.length === 0 && <div className="text-slate-500">No cloud AI calls today.</div>}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.4fr_1fr]">
        {/* Queue */}
        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <h3 className="font-display text-sm font-bold text-white">Local Inference Queue</h3>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => load()}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-white/5 hover:text-white"
                aria-label="Refresh queue"
              >
                <RefreshCw className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                disabled={busy !== null || !jobs?.available}
                onClick={() =>
                  act("pause", async () => {
                    const r = await api.setGpuQueuePaused(!jobs?.paused);
                    return r.paused ? "GPU queue paused. New jobs wait until you resume." : "GPU queue resumed.";
                  })
                }
                className={`${btn} flex items-center gap-1 ${
                  jobs?.paused
                    ? "border-emerald-400/30 bg-emerald-500/10 text-emerald-200"
                    : "border-amber-400/30 bg-amber-500/10 text-amber-200"
                }`}
              >
                {jobs?.paused ? <Play className="h-3 w-3" /> : <Pause className="h-3 w-3" />}
                {jobs?.paused ? "Resume" : "Pause"}
              </button>
            </div>
          </div>
          {jobs && !jobs.available ? (
            <div className="mt-3 text-xs text-amber-300">Background worker queue unavailable: {jobs.error}</div>
          ) : (
            <div className="mt-3 space-y-1 font-mono text-[11px]">
              {[...(jobs?.running ?? []).map((j) => ({ ...j, _s: "RUNNING" })), ...(jobs?.queued ?? []).map((j) => ({ ...j, _s: "QUEUED" }))].map((j) => (
                <div key={j.job_id} className="flex justify-between gap-2 rounded-lg px-2 py-1 hover:bg-white/[0.03]">
                  <span className="truncate text-slate-200">{j.function}</span>
                  <span className={j._s === "RUNNING" ? "text-emerald-300" : "text-slate-400"}>{j._s}</span>
                </div>
              ))}
              {(jobs?.running.length ?? 0) + (jobs?.queued.length ?? 0) === 0 && (
                <div className="text-slate-500">Queue is empty.</div>
              )}
              {(jobs?.recent ?? []).slice(0, 6).map((j) => (
                <div key={`r-${j.job_id}`} className="flex justify-between gap-2 px-2 py-0.5 text-slate-500">
                  <span className="truncate">{j.function}</span>
                  <span className={j.success ? "text-emerald-400/70" : "text-rose-400/80"}>
                    {j.status ?? (j.success ? "done" : "failed")} · {Math.round((j.duration_ms ?? 0) / 1000)}s
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Privacy gate */}
        <div className="surface-card rounded-2xl p-4">
          <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <Lock className="h-4 w-4 text-rose-400" /> Privacy Gate Routing
          </h3>
          <ul className="mt-3 space-y-2 text-xs">
            <li className="surface-inset rounded-xl p-2.5">
              <div className="text-slate-200">Sensitive files (IDs, bank, medical, tax, passwords)</div>
              <div className="font-mono text-[10px] text-emerald-300">→ local model only, never sent to the cloud</div>
            </li>
            <li className="surface-inset rounded-xl p-2.5">
              <div className="text-slate-200">
                Local-only folders ({localOnlyRoots.length}){localOnlyRoots.length ? `: ${localOnlyRoots.map((r) => r.name).join(", ")}` : ""}
              </div>
              <div className="font-mono text-[10px] text-emerald-300">→ local model only</div>
            </li>
            <li className="surface-inset rounded-xl p-2.5">
              <div className="text-slate-200">Matches a Smart Rule</div>
              <div className="font-mono text-[10px] text-sky-300">→ filed by rule, no AI call</div>
            </li>
            <li className="surface-inset rounded-xl p-2.5">
              <div className="text-slate-200">Everything else</div>
              <div className="font-mono text-[10px] text-violet-300">→ cheap cloud model, only while under the daily cap</div>
            </li>
          </ul>
        </div>
      </div>
    </div>
  );
}
