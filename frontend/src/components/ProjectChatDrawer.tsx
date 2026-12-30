import React, { useEffect, useState } from "react";
import PathText from "./PathText";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, MessageSquare, Send, Shield, X } from "lucide-react";
import { api, ApiError, ConversationTurn, errorMessage, RagCitation } from "../api/client";
import ConversationBar, { StaysHere } from "./ConversationBar";

const OPEN_KEY = "solid.chat.conversation";
const FORGOTTEN = "This answer was removed, because a file it used was sealed or deleted for good.";

interface ChatTurn {
  id: string;
  question: string;
  answer: string;
  method: string;
  note: string | null;
  is_private_local: boolean;
  citations: RagCitation[];
  forgotten?: boolean;
  /** Of an answer not kept, or a question running: the conversation it was asked in. */
  conversation?: string | null;
}

/** A kept turn as it is shown. Which answers stayed here follows from how they were made. */
function shownTurn(turn: ConversationTurn, position: number): ChatTurn {
  return {
    ...turn,
    id: `kept-${position}`,
    is_private_local: turn.method === "local_ai" || turn.method === "passages",
  };
}

const goneFromHere = (err: unknown) => err instanceof ApiError && err.status === 404;

const ANSWERED_BY: Record<string, string> = {
  none: "No answer",
  claude: "Answered by Claude Haiku",
  deepseek: "Answered by DeepSeek",
  local_ai: "Answered by local AI on this computer",
  passages: "Best-matching passages (no AI)",
};

function answeredBy(method: string): string {
  return ANSWERED_BY[method] ?? "";
}

/** One source of an answer: a PDF opens at its page, and any passage can be read here. */
function Source({ citation: c }: { citation: RagCitation }) {
  const [shown, setShown] = useState(false);
  // Only the browser's PDF viewer can jump to a page.
  const page = c.page_number != null && /\.pdf$/i.test(c.filename) ? `#page=${c.page_number}` : "";
  return (
    <div className="max-w-full">
      <span className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/4 px-2 py-0.5 text-[11px] text-sky-300">
        <a
          href={`/api/assets/${c.asset_id}/preview${page}`}
          target="_blank"
          rel="noreferrer"
          title={c.full_path}
          className="inline-flex items-center gap-1 hover:underline"
        >
          <FileText className="h-3 w-3 shrink-0" />
          <span>
            [{c.index}] <PathText value={c.filename} />
            {c.page_number != null ? ` · p.${c.page_number}` : ""}
            {c.heading ? ` · § ${c.heading}` : ""}
          </span>
        </a>
        <button
          type="button"
          onClick={() => setShown(!shown)}
          aria-expanded={shown}
          className="border-l border-white/10 pl-1.5 text-slate-400 hover:text-white"
        >
          {shown ? "Hide" : "Passage"}
        </button>
      </span>
      {shown && (
        <p className="mt-1 whitespace-pre-wrap rounded-lg bg-white/3 p-2 text-[11px] text-slate-300" dir="auto">
          {c.snippet}
        </p>
      )}
    </div>
  );
}

export default function ProjectChatDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [scope, setScope] = useState<string>("ALL");
  const [provider, setProvider] = useState<"auto" | "local">("auto");
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [openId, setOpenId] = useState<string | null>(() => localStorage.getItem(OPEN_KEY));
  // The question being asked, and one that was answered or failed but not kept.
  const [asking, setAsking] = useState<{ conversation: string | null; question: string } | null>(null);
  const [unkept, setUnkept] = useState<ChatTurn | null>(null);
  const queryClient = useQueryClient();

  const openConversation = (id: string | null) => {
    if (id) localStorage.setItem(OPEN_KEY, id);
    else localStorage.removeItem(OPEN_KEY);
    setOpenId(id);
  };

  // The same keys as the Projects & Hub screen: both show the list as it is now.
  const projects =
    useQuery({ queryKey: ["hub", "projects"], queryFn: api.listProjects, enabled: open, gcTime: 0 }).data ?? [];
  const categories =
    useQuery({ queryKey: ["hub", "categories"], queryFn: api.listCategories, enabled: open, gcTime: 0 }).data ?? [];
  const list = useQuery({
    queryKey: ["chat", "conversations"],
    queryFn: api.listConversations,
    enabled: open,
    gcTime: 0,
  });
  const current = useQuery({
    queryKey: ["chat", "conversation", openId],
    queryFn: () => api.getConversation(openId!),
    enabled: open && openId !== null,
    retry: false,
    gcTime: 0,
  });
  // Deleted since the window was last open: a new one, with no error page.
  useEffect(() => {
    if (goneFromHere(current.error)) openConversation(null);
  }, [current.error]);

  if (!open) return null;

  const kept = openId ? current.data : undefined;
  const here = (turn: { conversation?: string | null } | null) => turn !== null && turn.conversation === openId;
  const turns: ChatTurn[] = [...(kept?.turns ?? []).map(shownTurn), ...(here(unkept) ? [unkept!] : [])];
  const running = asking && here(asking) ? asking.question : null;
  const shownScope = kept ? (kept.scope_id ? `${kept.scope_type}:${kept.scope_id}` : "ALL") : scope;

  const chosenScope = () => {
    if (scope === "ALL") return {};
    const [type, id] = scope.split(":");
    return { scope_type: type as "PROJECT" | "CATEGORY", scope_id: id };
  };
  const reload = () => queryClient.invalidateQueries({ queryKey: ["chat"] });
  const failed = (question: string, err: unknown, conversation: string | null = openId): ChatTurn => ({
    id: "unkept",
    conversation,
    question,
    answer: `Error: ${errorMessage(err)}`,
    method: "error",
    note: null,
    is_private_local: true,
    citations: [],
  });

  // Only closes the open one: the first question makes the row, so no empty ones pile up.
  const newConversation = () => {
    openConversation(null);
    setUnkept(null);
  };

  const handleAsk = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!question.trim() || busy) return;
    setBusy(true);
    const currentQ = question.trim();
    setQuestion("");
    setUnkept(null);
    let id = openId;
    setAsking({ conversation: id, question: currentQ });
    try {
      if (!id) {
        // The first question starts a conversation, so nothing is lost when the window is closed.
        const made = (await api.newConversation(chosenScope())).id;
        id = made;
        // Not if the person has opened another one meanwhile.
        if (localStorage.getItem(OPEN_KEY) === null) openConversation(made);
        setAsking({ conversation: made, question: currentQ });
      }
      const asked: string = id;
      const before = asked === openId ? (kept?.turns.length ?? 0) : 0;
      const data = await api.askProjects({ question: currentQ, provider, conversation_id: asked });
      const after = await queryClient.fetchQuery({
        queryKey: ["chat", "conversation", asked],
        queryFn: () => api.getConversation(asked),
        staleTime: 0,
        gcTime: 0,
      });
      void queryClient.invalidateQueries({ queryKey: ["chat", "conversations"] });
      // A search that failed is answered with a notice and not kept: it is still shown.
      if (after.turns.length <= before) {
        setUnkept({
          id: "unkept",
          conversation: asked,
          question: currentQ,
          answer: data.answer || "No response.",
          method: data.method || "passages",
          note: data.note ?? null,
          is_private_local: Boolean(data.is_private_local),
          citations: data.citations || [],
        });
      }
    } catch (err) {
      // Deleted while it was asked: the question goes back into the box, under a new one.
      const gone = goneFromHere(err);
      if (gone && localStorage.getItem(OPEN_KEY) === id) {
        openConversation(null);
        setQuestion(currentQ);
      }
      setUnkept(failed(currentQ, err, gone ? null : id));
      void reload();
    } finally {
      setAsking(null);
      setBusy(false);
    }
  };

  const rename = async (id: string, title: string) => {
    try {
      await api.renameConversation(id, title);
    } catch (err) {
      setUnkept(failed("Rename", err));
    }
    await reload();
  };
  const remove = async (id: string) => {
    try {
      await api.deleteConversation(id);
      if (id === openId) openConversation(null);
    } catch (err) {
      setUnkept(failed("Delete", err));
    }
    await reload();
  };

  return (
    <div className="fixed inset-y-0 right-0 z-50 flex w-full max-w-lg flex-col border-l border-white/10 bg-[#090d17]/95 shadow-2xl backdrop-blur-xl">
      <div className="flex items-center justify-between border-b border-white/8 px-4 py-3">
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

      <ConversationBar
        conversations={list.data ?? []}
        openId={openId}
        onNew={newConversation}
        onOpen={openConversation}
        onRename={rename}
        onDelete={remove}
      />

      {/* Scope & Privacy Controls */}
      <div className="grid grid-cols-2 gap-2 border-b border-slate-800 bg-slate-950/60 p-3 text-xs">
        <select
          aria-label="Which files"
          value={shownScope}
          disabled={!!kept}
          title={kept ? "Fixed for this conversation. Start a new one for other files." : undefined}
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
          onChange={(e) => setProvider(e.target.value as "auto" | "local")}
          className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200"
        >
          <option value="auto">Auto (private files stay on this computer)</option>
          <option value="local">This computer only</option>
        </select>
      </div>

      {/* Chat Transcript */}
      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
        {kept?.private && <StaysHere />}
        {turns.length === 0 && !running && (
          <p className="text-slate-400">
            Ask anything across your linked files. Private files are only ever answered on this computer; other files may use cloud AI. If no AI is available you get the best-matching passages.
          </p>
        )}
        {turns.map((t) => (
          <div key={t.id} className="space-y-2">
            <div className="ml-8 rounded-xl bg-sky-600/20 p-3 text-sky-100">{t.question}</div>
            <div className="rounded-xl border border-slate-800 bg-slate-950 p-3 text-slate-200">
              <div className="mb-2 flex items-center justify-between text-[11px] text-slate-400">
                {/* "Not found" is neither passages nor an AI's answer. */}
                <span>{answeredBy(t.method === "passages" && t.answer === "Not found in your files." ? "none" : t.method)}</span>
                {t.is_private_local && (
                  <span className="inline-flex items-center gap-1 rounded-sm bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">
                    <Shield className="h-3 w-3" /> Stayed on this computer
                  </span>
                )}
              </div>
              {t.forgotten ? (
                <p className="italic text-slate-400">{FORGOTTEN}</p>
              ) : (
                <div className="whitespace-pre-wrap leading-relaxed">{t.answer}</div>
              )}
              {t.note && <p className="mt-2 text-[11px] text-amber-300">{t.note}</p>}
              {t.method !== "passages" && t.method !== "error" && t.citations.length > 0 && (
                <p className="mt-2 text-[11px] text-slate-500">
                  Each sentence names a file that holds its figures. That does not prove the file was read
                  correctly: open the source to check.
                </p>
              )}
              {t.citations.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-1.5 border-t border-white/8 pt-2">
                  {t.citations.map((c) => (
                    <Source key={`${c.asset_id}-${c.chunk_index ?? c.index}`} citation={c} />
                  ))}
                </div>
              )}
            </div>
          </div>
        ))}
        {running && <div className="ml-8 rounded-xl bg-sky-600/20 p-3 text-sky-100">{running}</div>}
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
