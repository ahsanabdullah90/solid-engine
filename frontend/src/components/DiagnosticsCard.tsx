import { useState } from "react";
import { api } from "../api/client";

/** Builds the diagnostics file and shows all of it before it can leave the screen. */
export default function DiagnosticsCard() {
  const [text, setText] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const collect = async () => {
    setBusy(true);
    setNote(null);
    try {
      setText((await api.diagnostics()).text);
    } catch (e) {
      setText(null);
      setNote(e instanceof Error ? e.message : "The diagnostics could not be collected.");
    } finally {
      setBusy(false);
    }
  };

  const save = () => {
    const url = URL.createObjectURL(new Blob([text ?? ""], { type: "text/plain" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `solid-engine-diagnostics-${new Date().toISOString().slice(0, 10)}.txt`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text ?? "");
      setNote("Copied.");
    } catch {
      setNote("It could not be copied. Use Save.");
    }
  };

  const button =
    "rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/8 disabled:opacity-50";

  return (
    <div className="surface-card space-y-3 rounded-2xl p-5">
      <h2 className="font-display text-sm font-bold text-white">Diagnostics</h2>
      <p className="text-xs text-slate-300">
        Versions, counts and errors, for someone who helps you with a fault. No file or folder
        names, paths, search words or keys. Nothing is sent. You decide who gets it.
      </p>
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={busy} onClick={() => void collect()} className={button}>
          {busy ? "Collecting…" : "Collect diagnostics"}
        </button>
        {text !== null && (
          <>
            <button type="button" onClick={save} className={button}>
              Save
            </button>
            <button type="button" onClick={() => void copy()} className={button}>
              Copy
            </button>
          </>
        )}
      </div>
      {note && <p role="status" className="text-xs text-slate-300">{note}</p>}
      {text !== null && (
        <pre
          aria-label="Diagnostics text"
          tabIndex={0}
          className="max-h-96 overflow-auto rounded-xl bg-black/30 p-3 text-[11px] text-slate-300"
        >
          {text}
        </pre>
      )}
    </div>
  );
}
