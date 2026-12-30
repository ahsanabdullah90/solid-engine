import { useState } from "react";
import { Pencil, Plus, Shield, Trash2 } from "lucide-react";

import { Conversation } from "../api/client";

const PRIVATE_WHY = "It used something private, so all its answers are made here.";

/** The mark on a conversation that is answered on this computer only. */
export function StaysHere() {
  return (
    <span
      title={PRIVATE_WHY}
      className="inline-flex items-center gap-1 rounded-sm bg-emerald-500/15 px-1.5 py-0.5 text-[11px] text-emerald-300"
    >
      <Shield className="h-3 w-3" /> Stays on this computer
    </span>
  );
}

/** The kept conversations: start, open, rename and delete. The newest is first. */
export default function ConversationBar({
  conversations,
  openId,
  onNew,
  onOpen,
  onRename,
  onDelete,
}: {
  conversations: Conversation[];
  openId: string | null;
  onNew: () => void;
  onOpen: (id: string) => void;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string) => void;
}) {
  const [renaming, setRenaming] = useState<{ id: string; title: string } | null>(null);

  return (
    <div className="border-b border-slate-800 p-2 text-xs">
      <button
        type="button"
        onClick={onNew}
        className="mb-1 inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/4 px-2.5 py-1 text-slate-200 hover:bg-white/8"
      >
        <Plus className="h-3 w-3" /> New conversation
      </button>
      <ul aria-label="Conversations" className="max-h-32 overflow-y-auto">
        {conversations.map((c) => (
          <li
            key={c.id}
            className={`flex items-center gap-2 rounded-lg px-2 py-1 ${c.id === openId ? "bg-white/8" : ""}`}
          >
            {renaming?.id === c.id ? (
              <form
                className="flex flex-1 gap-1"
                onSubmit={(e) => {
                  e.preventDefault();
                  const title = renaming.title.trim();
                  if (title) onRename(c.id, title);
                  setRenaming(null);
                }}
              >
                <input
                  autoFocus
                  aria-label="Conversation name"
                  maxLength={200}
                  value={renaming.title}
                  onChange={(e) => setRenaming({ id: c.id, title: e.target.value })}
                  onKeyDown={(e) => e.key === "Escape" && setRenaming(null)}
                  className="flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-white"
                />
                <button className="text-sky-300">Save</button>
              </form>
            ) : (
              <>
                <button
                  type="button"
                  onClick={() => onOpen(c.id)}
                  aria-current={c.id === openId}
                  dir="auto"
                  className="min-w-0 flex-1 truncate text-left text-slate-200 hover:text-white"
                >
                  {c.title}
                </button>
                {c.private && <StaysHere />}
                <span className="text-[10px] text-slate-500">{new Date(c.updated_at).toLocaleDateString()}</span>
                <button
                  type="button"
                  aria-label={`Rename ${c.title}`}
                  onClick={() => setRenaming({ id: c.id, title: c.title })}
                  className="text-slate-500 hover:text-white"
                >
                  <Pencil className="h-3 w-3" />
                </button>
                <button
                  type="button"
                  aria-label={`Delete ${c.title}`}
                  onClick={() => {
                    if (window.confirm("Delete this conversation? It can't be brought back.")) onDelete(c.id);
                  }}
                  className="text-slate-500 hover:text-rose-300"
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
