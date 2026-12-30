import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage } from "../api/client";
import FolderPathInput from "./FolderPathInput";

const INPUT = "rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white placeholder-slate-500";
const EMPTY = { name: "", ext: "", glob: "", words: "", from: "", target: "", to: "" };

/** A rule written by hand: which files, where they belong, and optionally the folder to offer. */
export default function NewRule({ onSaved }: { onSaved: () => void }) {
  const [open, setOpen] = useState(false);
  const [rule, setRule] = useState(EMPTY);
  const [saving, setSaving] = useState(false);
  const [said, setSaid] = useState<{ text: string; failed: boolean } | null>(null);
  const projects = useQuery({ queryKey: ["projects", "list"], queryFn: () => api.listProjects(), enabled: open });
  const categories = useQuery({ queryKey: ["categories", "list"], queryFn: () => api.listCategories(), enabled: open });
  const set = (field: keyof typeof EMPTY) => (value: string) => setRule((r) => ({ ...r, [field]: value }));

  const words = rule.words
    .split(",")
    .map((w) => w.trim())
    .filter(Boolean);
  const someFiles = !!(rule.ext.trim() || rule.glob.trim() || rule.from.trim() || words.length);
  const ready = !!(rule.name.trim() && rule.target && someFiles);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    setSaving(true);
    setSaid(null);
    try {
      const [target_type, target_id] = rule.target.split(":") as ["PROJECT" | "CATEGORY", string];
      await api.createRule({
        name: rule.name.trim(),
        priority: 100,
        ext: rule.ext.trim() || null,
        filename_glob: rule.glob.trim() || null,
        keyword_any: words,
        path_prefix: rule.from.trim() || null,
        target_type,
        target_id,
        auto_move_folder: rule.to.trim() || null,
      });
      setRule(EMPTY);
      setSaid({
        text: 'Rule saved. It applies to files sorted from now on. "Try the rules" shows what it would match.',
        failed: false,
      });
      onSaved();
    } catch (err) {
      setSaid({ text: errorMessage(err), failed: true });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mb-3 space-y-2">
      <button type="button" onClick={() => setOpen(!open)} className="text-xs text-sky-300 hover:underline">
        {open ? "Close the new rule" : "New rule"}
      </button>
      {open && (
        <form onSubmit={save} className="surface-inset space-y-2 rounded-xl p-3">
          <input aria-label="Rule name" value={rule.name} onChange={(e) => set("name")(e.target.value)} placeholder="Rule name" className={`${INPUT} w-full`} />
          <p className="text-xs text-slate-400">The files it is for. Fill in at least one; all that you fill in must fit.</p>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <input aria-label="File type" value={rule.ext} onChange={(e) => set("ext")(e.target.value)} placeholder="Type, such as .pdf" className={INPUT} />
            <input aria-label="Name pattern" value={rule.glob} onChange={(e) => set("glob")(e.target.value)} placeholder="Name, such as bill*" className={INPUT} />
            <input aria-label="Words" value={rule.words} onChange={(e) => set("words")(e.target.value)} placeholder="Any of these words (comma)" className={INPUT} />
          </div>
          <FolderPathInput id="rule-from" label="Files in this folder and the folders inside it" value={rule.from} onChange={set("from")} placeholder="Only files in this folder and the folders inside it (optional)" />
          <select aria-label="They belong to" value={rule.target} onChange={(e) => set("target")(e.target.value)} className={INPUT}>
            <option value="">They belong to…</option>
            {(projects.data ?? []).map((p) => (
              <option key={p.id} value={`PROJECT:${p.id}`}>
                Project: {p.name}
              </option>
            ))}
            {(categories.data ?? []).map((c) => (
              <option key={c.id} value={`CATEGORY:${c.id}`}>
                Category: {c.name}
              </option>
            ))}
          </select>
          <FolderPathInput id="rule-to" label="Move them to" value={rule.to} onChange={set("to")} placeholder="Move them to (optional)" />
          {rule.to.trim() && (
            <p className="text-xs text-amber-300">
              A rule never moves a file by itself: each move waits for your yes in the Inbox. A rule with its own folder
              can offer to take a file out of a private folder, so look at where it goes before you say yes.
            </p>
          )}
          <button disabled={!ready || saving} className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs text-white disabled:opacity-50">
            Save rule
          </button>
          {said && (
            <p role={said.failed ? "alert" : "status"} className={`text-xs ${said.failed ? "text-rose-300" : "text-emerald-300"}`}>
              {said.text}
            </p>
          )}
        </form>
      )}
    </div>
  );
}
