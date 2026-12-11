import React, { useEffect, useState } from "react";
import { FileText, MessageSquare, Send, Shield, X } from "lucide-react";
import { api, Category, Project, RagCitation } from "../api/client";

interface ChatTurn {
  id: string;
  question: string;
  answer: string;
  model_used: string;
  is_private_local: boolean;
  citations: RagCitation[];
}

export default function ProjectChatDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [scope, setScope] = useState<string>("ALL");
  const [provider, setProvider] = useState<"auto" | "local" | "deepseek" | "claude">("auto");
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [turns, setTurns] = useState<ChatTurn[]>([]);

  useEffect(() => {
    if (!open) return;
    Promise.all([api.listProjects(), api.listCategories()])
      .then(([p, c]) => {
        setProjects(p);
        setCategories(c);
      })
      .catch(() => {});
  }, [open]);

  if (!open) return null;

  const handleAsk = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!question.trim() || busy) return;
    setBusy(true);
    const currentQ = question.trim();
    setQuestion("");

    let scope_type: "PROJECT" | "CATEGORY" | null = null;
    let scope_id: string | null = null;
    if (scope !== "ALL") {
      const [t, id] = scope.split(":");
      scope_type = t as "PROJECT" | "CATEGORY";
      scope_id = id;
    }

    try {
      const data = await api.askProjects({ question: currentQ, scope_type, scope_id, provider });
      setTurns((prev) => [
        ...prev,
        {
          id: String(Date.now()),
          question: currentQ,
          answer: data.answer || "No response.",
          model_used: data.model_used || "unknown",
          is_private_local: Boolean(data.is_private_local),
          citations: data.citations || [],
        },
      ]);
    } catch (err) {
      setTurns((prev) => [
        ...prev,
        {
          id: String(Date.now()),
          question: currentQ,
          answer: `Error: ${String(err)}`,
          model_used: "error",
          is_private_local: true,
          citations: [],
        },
      ]);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-y-0 right-0 z-50 flex w-full max-w-lg flex-col border-l border-white/10 bg-[#090d17]/95 shadow-2xl backdrop-blur-xl">
      <div className="flex items-center justify-between border-b border-white/[0.08] px-4 py-3">
        <div className="flex items-center gap-2 font-display font-medium text-white">
          <MessageSquare className="h-4 w-4 text-indigo-400" />
          <span>Ask Your Projects</span>
        </div>
        <button
          onClick={onClose}
          className="rounded-lg p-1 text-slate-400 hover:bg-white/10 hover:text-white"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Scope & Privacy Controls */}
      <div className="grid grid-cols-2 gap-2 border-b border-slate-800 bg-slate-950/60 p-3 text-xs">
        <select
          value={scope}
          onChange={(e) => setScope(e.target.value)}
          className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200"
        >
          <option value="ALL">All Tracked Files</option>
          <optgroup label="Projects">
            {projects.map((p) => (
              <option key={p.id} value={`PROJECT:${p.id}`}>{p.name}</option>
            ))}
          </optgroup>
          <optgroup label="Personal Categories">
            {categories.map((c) => (
              <option key={c.id} value={`CATEGORY:${c.id}`}>
                {c.name} {c.is_sensitive ? "(Private Local)" : ""}
              </option>
            ))}
          </optgroup>
        </select>

        <select
          value={provider}
          onChange={(e) => setProvider(e.target.value as "auto" | "local" | "deepseek" | "claude")}
          className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200"
        >
          <option value="auto">Auto (Privacy-First)</option>
          <option value="local">Local RTX 3070 Ti Only</option>
          <option value="deepseek">DeepSeek (Fast/Bulk)</option>
          <option value="claude">Claude (Deep Synthesis)</option>
        </select>
      </div>

      {/* Chat Transcript */}
      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
        {turns.length === 0 && (
          <p className="text-slate-400">
            Ask anything across your linked files. Sensitive categories and <code>local_only</code> roots automatically stay 100% on your RTX 3070 Ti.
          </p>
        )}
        {turns.map((t) => (
          <div key={t.id} className="space-y-2">
            <div className="ml-8 rounded-xl bg-sky-600/20 p-3 text-sky-100">{t.question}</div>
            <div className="rounded-xl border border-slate-800 bg-slate-950 p-3 text-slate-200">
              <div className="mb-2 flex items-center justify-between text-[11px] text-slate-400">
                <span>Model: {t.model_used}</span>
                {t.is_private_local && (
                  <span className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">
                    <Shield className="h-3 w-3" /> 100% Local GPU
                  </span>
                )}
              </div>
              <div className="whitespace-pre-wrap leading-relaxed">{t.answer}</div>
              {t.citations.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-1.5 border-t border-white/[0.08] pt-2">
                  {t.citations.map((c) => (
                    <a
                      key={`${c.asset_id}-${c.chunk_index ?? c.index}`}
                      href={`/api/assets/${c.asset_id}/preview`}
                      target="_blank"
                      rel="noreferrer"
                      title={c.full_path}
                      className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.04] px-2 py-0.5 text-[11px] text-sky-300 hover:bg-white/[0.08]"
                    >
                      <FileText className="h-3 w-3 shrink-0" />
                      <span>
                        [{c.index}] {c.filename}
                        {c.page_number != null ? ` · p.${c.page_number}` : ""}
                        {c.heading ? ` · § ${c.heading}` : ""}
                      </span>
                    </a>
                  ))}
                </div>
              )}
            </div>
          </div>
        ))}
      </div>

      {/* Input */}
      <form onSubmit={handleAsk} className="flex gap-2 border-t border-slate-800 p-3">
        <input
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask about your project docs, invoices, or notes..."
          className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
        />
        <button
          disabled={busy}
          className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
        >
          <Send className="h-3.5 w-3.5" /> {busy ? "..." : "Ask"}
        </button>
      </form>
    </div>
  );
}
