import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Cpu, DollarSign, Lock, Pause, Play, Power, PowerOff, RefreshCw } from "lucide-react";
import { api, errorMessage } from "../api/client";
import ApiKeysCard from "../components/ApiKeysCard";
import GpuModelsNotice from "../components/GpuModelsNotice";

const IDLE_CHOICES = [60, 90, 180];
const CAP_CHOICES = [1, 2, 5];

function shortTime(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "—";
}

/**
 * The first part of each key is a group of api/liveEvents.ts. Much here changes with no event
 * (memory, the local model, the queue), so it is also asked again every 10 seconds.
 * gcTime 0: nothing kept from an earlier visit is shown as the current state.
 */
const POLL = { refetchInterval: 10000, gcTime: 0 } as const;

export default function GpuPipelinePage() {
  // Each panel updates as soon as its own call returns; a slow Redis/Ollama never blocks the rest.
  const gpuQuery = useQuery({ queryKey: ["gpu", "status"], queryFn: () => api.gpuStatus(), ...POLL });
  const vlmQuery = useQuery({ queryKey: ["gpu", "vlm"], queryFn: () => api.vlmStatus(), ...POLL });
  const jobsQuery = useQuery({ queryKey: ["gpu", "jobs"], queryFn: () => api.gpuJobs(), ...POLL });
  const usageQuery = useQuery({ queryKey: ["gpu", "usage"], queryFn: () => api.usageBreakdown(), ...POLL });
  const settingsQuery = useQuery({ queryKey: ["system", "runtime-settings"], queryFn: () => api.runtimeSettings(), ...POLL });
  const rootsQuery = useQuery({ queryKey: ["system", "roots"], queryFn: () => api.listRoots(), ...POLL });
  const queries = [gpuQuery, vlmQuery, jobsQuery, usageQuery, settingsQuery, rootsQuery];
  const gpu = gpuQuery.data;
  const vlm = vlmQuery.data;
  const jobs = jobsQuery.data;
  const usage = usageQuery.data;
  const settings = settingsQuery.data;
  const roots = rootsQuery.data ?? [];
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = async () => {
    await Promise.allSettled(queries.map((q) => q.refetch()));
  };

  /** The buttons stay off until what they act on is loaded again. */
  const act = async (label: string, fn: () => Promise<string | void>) => {
    setBusy(label);
    setNotice(null);
    try {
      const msg = await fn();
      if (msg) setNotice(msg);
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      await load();
      setBusy(null);
    }
  };
  // A switch or a choice is only offered when its current state is known.
  const settingsUnknown = !settings || settingsQuery.isRefetchError;
  const failure = queries.find((q) => q.isError)?.error;
  const mayBeOld = queries.some((q) => q.isRefetchError);

  const hasVram = Boolean(gpu && gpu.vram_total_mb > 0);
  const totalMb = hasVram ? gpu!.vram_total_mb : 0;
  const usedMb = hasVram ? (gpu?.vram_used_mb ?? 0) : 0;
  const vlmMb = hasVram ? Math.min(usedMb, Math.round((vlm?.size_vram_bytes ?? 0) / 1024 ** 2)) : 0;
  const otherMb = Math.max(0, usedMb - vlmMb);
  const pctOf = (mb: number) => (totalMb > 0 ? `${Math.min(100, (mb / totalMb) * 100)}%` : "0%");
  const isVisionModel = Boolean(vlm?.model?.includes("vl"));

  const idle = settings?.gpu_idle_unload_seconds;
  const idleVal = typeof idle?.value === "number" ? idle.value : undefined;
  const cap = settings?.daily_api_spend_cap_usd;
  const capVal = typeof cap?.value === "number" ? cap.value : undefined;
  const capDefault = typeof cap?.default === "number" ? cap.default : 2.0;
  const localGpuSetting = settings?.enable_local_gpu;
  const localGpuEnabled =
    typeof localGpuSetting?.value === "boolean" ? localGpuSetting.value : (gpu?.enabled ?? true);
  // Says only what this computer has: a graphics card, and the cloud services with a key.
  const keys = useQuery({ queryKey: ["system", "api-keys"], queryFn: () => api.apiKeys(), ...POLL }).data;
  const cloudNames = keys
    ? [keys.deepseek.configured && "DeepSeek", keys.anthropic.configured && "Claude"].filter(Boolean)
    : null;
  const cloudWords = !cloudNames
    ? ""
    : cloudNames.length
      ? ` Cloud AI: ${cloudNames.join(" and ")}, within the daily cap.`
      : " No cloud AI is set up.";
  const privateStaySetting = settings?.private_categories_stay_local;
  const privateStayLocal =
    typeof privateStaySetting?.value === "boolean" ? privateStaySetting.value : true;
  const spend = usage?.today_spend_usd ?? 0;
  const capValue = usage?.daily_cap_usd ?? capVal ?? 0;
  const spendPct = capValue > 0 ? Math.min(100, Math.round((spend / capValue) * 100)) : 0;
  const localOnlyRoots = roots.filter((r) => r.local_only);

  const btn =
    "rounded-lg border px-2.5 py-1 font-mono text-[11px] font-semibold transition disabled:opacity-50";

  return (
    <div className="space-y-4">
      {failure && (
        <div role="alert" className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
          {mayBeOld ? "Could not refresh" : "Could not load everything"} ({errorMessage(failure)}).
          {mayBeOld && " What you see may be old."}{" "}
          <button type="button" onClick={() => void load()} className="underline">
            Try again
          </button>
        </div>
      )}

      {notice && (
        <div className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">{notice}</div>
      )}

      <GpuModelsNotice onInstalled={() => void Promise.allSettled(queries.map((q) => q.refetch()))} />

      {/* Compute Mode Banner */}
      <div className="surface-card flex flex-wrap items-center justify-between gap-3 rounded-2xl p-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="font-display text-sm font-bold text-white">Compute Mode</span>
            <span
              className={`rounded-full px-2.5 py-0.5 font-mono text-[10px] font-semibold ${
                localGpuEnabled
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-indigo-500/20 text-indigo-200"
              }`}
            >
              {!localGpuEnabled ? "Local AI off" : !gpu ? "Local AI on" : hasVram ? "Uses the graphics card" : "Uses the processor"}
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            {!localGpuEnabled
              ? "Local AI is off. Search by words and the privacy check still run on this computer."
              : !gpu
                ? "Local AI is on."
                : hasVram
                  ? "Local AI runs on this computer's graphics card."
                  : "Local AI runs on this computer's processor. No NVIDIA graphics card was found."}
            {cloudWords}
          </p>
        </div>
        <button
          type="button"
          disabled={busy !== null || settingsUnknown}
          onClick={() =>
            act("mode", async () => {
              await api.updateRuntimeSettings({ enable_local_gpu: !localGpuEnabled });
              return !localGpuEnabled ? "Local AI turned on." : "Local AI turned off.";
            })
          }
          className={`${btn} shrink-0 ${
            localGpuEnabled
              ? "border-indigo-400/40 bg-indigo-500/15 text-indigo-200 hover:bg-indigo-500/25"
              : "border-emerald-400/40 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25"
          }`}
        >
          {localGpuEnabled ? "Turn local AI off" : "Turn local AI on"}
        </button>
      </div>

      <div className="surface-card flex flex-wrap items-center justify-between gap-3 rounded-2xl p-4">
        <div>
          <span className="font-display text-sm font-bold text-white">Private categories</span>
          <p className="mt-1 text-xs text-slate-400">
            {!settings
              ? "Checking…"
              : privateStayLocal
              ? "Files in Finance, Identity or Health stay on this computer. No cloud AI is used for them."
              : "Files in private categories may use cloud AI. Files with sensitive words or in local-only folders still stay here."}
          </p>
        </div>
        <button
          type="button"
          disabled={busy !== null || settingsUnknown}
          onClick={() =>
            act("private", async () => {
              await api.updateRuntimeSettings({ private_categories_stay_local: !privateStayLocal });
              return !privateStayLocal
                ? "Private categories stay on this computer."
                : "Private categories may use cloud AI.";
            })
          }
          className={`${btn} shrink-0 ${
            privateStayLocal
              ? "border-indigo-400/40 bg-indigo-500/15 text-indigo-200 hover:bg-indigo-500/25"
              : "border-emerald-400/40 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25"
          }`}
        >
          {privateStayLocal ? "Allow cloud for these" : "Keep these on this computer"}
        </button>
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        {/* VRAM + VLM */}
        {!localGpuEnabled ? (
          <div className="surface-card flex flex-col justify-between rounded-2xl p-4">
            <div>
              <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
                <Cpu className="h-4 w-4 text-indigo-400" /> Local AI is off
              </h3>
              <p className="mt-2 text-xs text-slate-400">
                Search by words, finding similar files and pictures, and the privacy check still run on this
                computer. Sensitive and local-only files never leave it.
              </p>
            </div>
            <div className="surface-inset mt-4 rounded-xl p-3 font-mono text-[11px] text-slate-300">
              To read scans, turn speech into text or let a local model look at files, click <span className="text-emerald-300">Turn local AI on</span> above.
            </div>
          </div>
        ) : (
        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
              <Cpu className="h-4 w-4 text-emerald-400" />{" "}
              {hasVram
                ? `${gpu?.device_name || "GPU"} VRAM`
                : gpu?.device_name && gpu.device_name !== "CPU fallback"
                  ? gpu.device_name
                  : "Local Compute"}
            </h3>
            <span className="font-mono text-[11px] text-slate-400 tabular-nums">
              {hasVram
                ? `${(usedMb / 1024).toFixed(1)} / ${(totalMb / 1024).toFixed(1)} GB`
                : "Processor only"}
            </span>
          </div>
          {hasVram ? (
            <>
              <div className="mt-3 flex h-3 w-full overflow-hidden rounded-full bg-slate-900 ring-1 ring-white/5">
                <div className="h-full bg-teal-400" style={{ width: pctOf(otherMb) }} title="Search model and other" />
                <div className="h-full bg-violet-500" style={{ width: pctOf(vlmMb) }} title="Local AI model" />
              </div>
              <div className="mt-1.5 flex flex-wrap gap-3 font-mono text-[10px] text-slate-400">
                <span><span className="mr-1 inline-block h-2 w-2 rounded-xs bg-teal-400" />Search model and other {(otherMb / 1024).toFixed(1)} GB</span>
                <span><span className="mr-1 inline-block h-2 w-2 rounded-xs bg-violet-500" />Local AI model {(vlmMb / 1024).toFixed(1)} GB</span>
              </div>
            </>
          ) : (
            <p className="mt-2 text-xs text-slate-400">
              Running local AI on the processor (no NVIDIA graphics card found).
            </p>
          )}

          <div className="surface-inset mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl p-3 text-xs">
            <div>
              <div className="font-mono text-white">{vlm?.model ?? "local AI model"}</div>
              <div className="font-mono text-[10px] text-slate-400">
                {!vlm
                  ? "checking…"
                  : !vlm.reachable
                    ? "Ollama (the local AI program) is not reachable"
                    : vlm.loaded
                      ? `Loaded · unloads ${shortTime(vlm.expires_at)}`
                      : "Not loaded"}
              </div>
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={busy !== null || vlmQuery.isRefetchError || !vlm?.reachable || vlm.loaded}
                onClick={() =>
                  act("load", async () => {
                    const res = await api.loadVlm();
                    if (!res.loaded) return "Load requested.";
                    return isVisionModel ? "Vision model loaded." : "Local AI model loaded.";
                  })
                }
                className={`${btn} flex items-center gap-1 border-emerald-400/30 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20`}
              >
                <Power className="h-3 w-3" /> {busy === "load" ? "Loading…" : "Load"}
              </button>
              <button
                type="button"
                disabled={busy !== null || vlmQuery.isRefetchError || !vlm?.loaded}
                onClick={() =>
                  act("evict", async () => {
                    await api.evictVlm();
                    return isVisionModel
                      ? "Vision model unloaded from VRAM."
                      : "Local AI model unloaded.";
                  })
                }
                className={`${btn} flex items-center gap-1 border-rose-400/30 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20`}
              >
                <PowerOff className="h-3 w-3" /> Unload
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
                  disabled={busy !== null || settingsUnknown}
                  onClick={() =>
                    act("idle", async () => {
                      await api.updateRuntimeSettings({ gpu_idle_unload_seconds: s });
                      return `Idle models now unload after ${s}s.`;
                    })
                  }
                  className={`${btn} ${
                    idleVal === s
                      ? "border-indigo-400/60 bg-indigo-500/25 text-white"
                      : "border-white/10 bg-white/3 text-slate-300 hover:bg-white/8"
                  }`}
                >
                  {s}s
                </button>
              ))}
            </div>
          </div>
        </div>
        )}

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
                  disabled={busy !== null || settingsUnknown}
                  onClick={() =>
                    act("cap", async () => {
                      await api.updateRuntimeSettings({ daily_api_spend_cap_usd: c });
                      return `Daily cloud AI cap set to $${c}.`;
                    })
                  }
                  className={`${btn} ${
                    capVal === c
                      ? "border-violet-400/60 bg-violet-500/25 text-white"
                      : "border-white/10 bg-white/3 text-slate-300 hover:bg-white/8"
                  }`}
                >
                  ${c}
                </button>
              ))}
            </div>
          </div>
          <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-900">
            <div className="h-full bg-linear-to-r/srgb from-violet-500 to-teal-400" style={{ width: `${spendPct}%` }} />
          </div>
          {cap?.overridden && (
            <button
              type="button"
              disabled={busy !== null || settingsUnknown}
              onClick={() =>
                act("cap", async () => {
                  await api.updateRuntimeSettings({ daily_api_spend_cap_usd: null });
                  return "Cap reset to the .env default.";
                })
              }
              className="mt-1 text-[10px] text-slate-400 underline hover:text-white"
            >
              Reset to default (${capDefault.toFixed(2)})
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
            {usage?.unpriced_models?.map((model) => (
              <div key={model} className="text-amber-300">{model}: price not known, counted high.</div>
            ))}
          </div>
        </div>
      </div>

      <ApiKeysCard />

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.4fr_1fr]">
        {/* Queue */}
        <div className="surface-card rounded-2xl p-4">
          <div className="flex items-center justify-between">
            <h3 className="font-display text-sm font-bold text-white">Local AI jobs</h3>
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
                disabled={busy !== null || jobsQuery.isRefetchError || !jobs?.available}
                onClick={() =>
                  act("pause", async () => {
                    const r = await api.setGpuQueuePaused(!jobs?.paused);
                    return r.paused ? "Job queue paused. New jobs wait until you resume." : "Job queue resumed.";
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
                <div key={j.job_id} className="flex justify-between gap-2 rounded-lg px-2 py-1 hover:bg-white/3">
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
            <Lock className="h-4 w-4 text-rose-400" /> Where files are looked at
          </h3>
          <ul className="mt-3 space-y-2 text-xs">
            <li className="surface-inset rounded-xl p-2.5">
              <div className="text-slate-200">Sensitive files (IDs, bank, medical, tax, passwords)</div>
              <div className="font-mono text-[10px] text-emerald-300">→ local model only, never sent to the cloud</div>
            </li>
            <li className="surface-inset rounded-xl p-2.5">
              <div className="text-slate-200">
                Local-only folders ({rootsQuery.data ? localOnlyRoots.length : "…"}){localOnlyRoots.length ? `: ${localOnlyRoots.map((r) => r.name).join(", ")}` : ""}
              </div>
              <div className="font-mono text-[10px] text-emerald-300">→ local model only</div>
            </li>
            <li className="surface-inset rounded-xl p-2.5">
              <div className="text-slate-200">Matches a Smart Rule</div>
              <div className="font-mono text-[10px] text-sky-300">→ filed by rule, no AI call</div>
            </li>
            <li className="surface-inset rounded-xl p-2.5">
              <div className="text-slate-200">Everything else</div>
              <div className="font-mono text-[10px] text-violet-300">{cloudNames && !cloudNames.length ? "→ on this computer: no cloud AI is set up" : "→ a low-cost cloud model, only while under the daily cap"}</div>
            </li>
          </ul>
        </div>
      </div>
    </div>
  );
}
