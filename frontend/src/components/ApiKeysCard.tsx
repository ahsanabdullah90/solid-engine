import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, KeyRound, ShieldAlert, Trash2 } from "lucide-react";
import { api, ApiKeysStatus, ApiKeyTestResult, ApiProviderId, errorMessage } from "../api/client";

const PROVIDERS: { id: ApiProviderId; title: string; subtitle: string; placeholder: string }[] = [
  {
    id: "anthropic",
    title: "Anthropic (Claude Haiku)",
    subtitle: "Second-opinion sorting, image vision, expiry checks, and non-private project chat",
    placeholder: "sk-ant-...",
  },
  {
    id: "deepseek",
    title: "DeepSeek",
    subtitle: "Low-cost bulk classification and fallback project chat for non-private files",
    placeholder: "sk-...",
  },
];

const SOURCE_BADGE: Record<"secret_store" | "env" | "none", [string, string]> = {
  secret_store: ["Saved in app", "bg-emerald-500/15 text-emerald-300"],
  env: ["From .env", "bg-sky-500/15 text-sky-300"],
  none: ["Not set", "bg-slate-500/15 text-slate-400"],
};

const STATUS = ["system", "api-keys"] as const;

/** Local encrypted API key setup & zero-cost connection test panel. */
export default function ApiKeysCard() {
  const queryClient = useQueryClient();
  // Only the masked status is kept. A typed key stays in this component and is never cached.
  const query = useQuery({ queryKey: STATUS, queryFn: () => api.apiKeys(), gcTime: 0 });
  const status = query.data;
  const [inputs, setInputs] = useState<Record<ApiProviderId, string>>({ anthropic: "", deepseek: "" });
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Partial<Record<ApiProviderId, ApiKeyTestResult>>>({});

  const show = async (next: ApiKeysStatus) => {
    await queryClient.cancelQueries({ queryKey: STATUS }); // an older answer must not come after
    queryClient.setQueryData(STATUS, next);
  };

  const handleSave = async (provider: ApiProviderId) => {
    const val = inputs[provider].trim();
    if (!val) return;
    setBusy(`save-${provider}`);
    setNotice(null);
    try {
      const next = await api.updateApiKeys({ [provider]: val });
      await show(next);
      setInputs((prev) => ({ ...prev, [provider]: "" }));
      setNotice(`Saved ${provider === "anthropic" ? "Anthropic" : "DeepSeek"} key securely on this computer.`);
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const handleClear = async (provider: ApiProviderId) => {
    setBusy(`clear-${provider}`);
    setNotice(null);
    try {
      const next = await api.updateApiKeys({ [provider]: null });
      await show(next);
      setTestResults((prev) => ({ ...prev, [provider]: undefined }));
      setNotice(`Cleared saved ${provider === "anthropic" ? "Anthropic" : "DeepSeek"} key.`);
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const handleTest = async (provider: ApiProviderId) => {
    setBusy(`test-${provider}`);
    setNotice(null);
    try {
      const draft = inputs[provider].trim();
      const res = await api.testApiKey(provider, draft || undefined);
      setTestResults((prev) => ({ ...prev, [provider]: res }));
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="surface-card rounded-2xl p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 font-display text-sm font-bold text-white">
          <KeyRound className="h-4 w-4 text-sky-400" /> Cloud AI API Keys
        </h3>
        <span className="font-mono text-[10px] text-slate-400">
          Encrypted locally (DPAPI / 0600) · private files still never leave this PC
        </span>
      </div>

      {query.isError && (
        <div role="alert" className="mt-3 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          Could not check the saved keys ({errorMessage(query.error)}).{" "}
          <button type="button" onClick={() => void query.refetch()} className="underline">
            Try again
          </button>
        </div>
      )}

      {notice && (
        <div className="mt-3 rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-3 py-2 text-xs text-indigo-200">
          {notice}
        </div>
      )}

      <div className="mt-3 grid grid-cols-1 gap-3 xl:grid-cols-2">
        {PROVIDERS.map((p) => {
          const info = status?.[p.id];
          // Not "Not set" while it is not known.
          const [badgeLabel, badgeCls] = info ? SOURCE_BADGE[info.source] : ["Checking…", SOURCE_BADGE.none[1]];
          const draft = inputs[p.id];
          const testRes = testResults[p.id];
          const canTest = Boolean(draft.trim() || info?.configured);

          return (
            <div key={p.id} className="surface-inset space-y-2.5 rounded-xl p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-xs font-semibold text-white">{p.title}</div>
                  <div className="text-[11px] text-slate-400">{p.subtitle}</div>
                </div>
                <span className={`rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold ${badgeCls}`}>
                  {badgeLabel}
                </span>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[10px] text-slate-400">
                <span>Key: {info?.masked ?? "none"}</span>
                <span>Model: {info?.model ?? "default"}</span>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="password"
                  autoComplete="off"
                  aria-label={`${p.title} API key`}
                  value={draft}
                  disabled={busy !== null}
                  onChange={(e) => setInputs((prev) => ({ ...prev, [p.id]: e.target.value }))}
                  placeholder={info?.configured ? "Paste new key to replace…" : p.placeholder}
                  className="min-w-48 flex-1 rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 font-mono text-xs text-white placeholder-slate-500 disabled:opacity-50"
                />
                <button
                  type="button"
                  disabled={busy !== null || !draft.trim()}
                  onClick={() => void handleSave(p.id)}
                  className="rounded-lg border border-emerald-400/30 bg-emerald-500/15 px-2.5 py-1.5 font-mono text-[11px] font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
                >
                  {busy === `save-${p.id}` ? "Saving…" : "Save"}
                </button>
                <button
                  type="button"
                  disabled={busy !== null || !canTest}
                  onClick={() => void handleTest(p.id)}
                  className="rounded-lg border border-sky-400/30 bg-sky-500/15 px-2.5 py-1.5 font-mono text-[11px] font-semibold text-sky-200 hover:bg-sky-500/25 disabled:opacity-50"
                >
                  {busy === `test-${p.id}` ? "Testing…" : "Test"}
                </button>
                {info?.source === "secret_store" && (
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => void handleClear(p.id)}
                    aria-label={`Clear saved ${p.title} key`}
                    className="rounded-lg border border-rose-400/30 bg-rose-500/10 p-1.5 text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>

              {testRes && (
                <div
                  className={`flex items-start gap-1.5 rounded-lg px-2.5 py-1.5 text-[11px] ${
                    testRes.ok
                      ? "border border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                      : "border border-rose-500/30 bg-rose-500/10 text-rose-200"
                  }`}
                >
                  {testRes.ok ? (
                    <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  ) : (
                    <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-400" />
                  )}
                  <span>{testRes.message}</span>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
