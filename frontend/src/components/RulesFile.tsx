import { useRef, useState } from "react";
import { api, errorMessage, RulesImportReport } from "../api/client";

const BUTTON = "rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-slate-200 hover:bg-white/8 disabled:opacity-50";

/** Keep the rules as a file, or add the rules of one after seeing what it would add. */
export default function RulesFile({ onAdded }: { onAdded: () => void }) {
  const picker = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [shown, setShown] = useState<{ content: string; report: RulesImportReport } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [left, setLeft] = useState<{ name: string; reason: string }[]>([]);

  const act = async (run: () => Promise<void>) => {
    setBusy(true);
    setNotice(null);
    setLeft([]);
    try {
      await run();
    } catch (err) {
      setNotice(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const save = () =>
    act(async () => {
      const out = await api.exportRules();
      const url = URL.createObjectURL(new Blob([JSON.stringify(out.file, null, 2)], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "solid-engine-rules.json";
      link.click();
      URL.revokeObjectURL(url);
      setLeft(out.left_out);
      if (out.left_out.length) setNotice("Saved, without these rules:");
    });

  const read = (file: File) =>
    act(async () => {
      const content = await file.text();
      setShown({ content, report: await api.importRules(content, false) });
    });

  const add = (content: string) =>
    act(async () => {
      const report = await api.importRules(content, true);
      setShown(null);
      setNotice(`Added ${report.names.length} rule(s), all switched off.`);
      onAdded();
    });

  const notes = shown ? shown.report.skipped : left;
  return (
    <div className="w-full space-y-2 text-xs">
      <div className="flex flex-wrap justify-end gap-2">
        <button type="button" disabled={busy} onClick={save} className={BUTTON}>
          Save rules to a file
        </button>
        <button type="button" disabled={busy} onClick={() => picker.current?.click()} className={BUTTON}>
          Add rules from a file
        </button>
        <input
          ref={picker}
          type="file"
          accept=".json,application/json"
          aria-label="Rules file"
          className="hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = ""; // the same file can be picked again
            if (file) void read(file);
          }}
        />
      </div>
      {notice && <p className="text-indigo-200">{notice}</p>}
      {shown && (
        <div className="surface-inset space-y-1 rounded-xl p-3 text-slate-200">
          <p>{shown.report.names.length ? "This file would add, all switched off:" : "This file adds nothing."}</p>
          <ul className="list-disc pl-5" dir="auto">
            {shown.report.names.map((name, i) => (
              <li key={i}>{name}</li>
            ))}
          </ul>
          {shown.report.skipped.length > 0 && <p className="text-amber-200">Left out:</p>}
        </div>
      )}
      {notes.length > 0 && (
        <ul className="list-disc pl-5 text-amber-200" dir="auto">
          {notes.map((note, i) => (
            <li key={i}>
              {note.name}: {note.reason}
            </li>
          ))}
        </ul>
      )}
      {shown && (
        <div className="flex justify-end gap-2">
          <button type="button" disabled={busy} onClick={() => setShown(null)} className={BUTTON}>
            Cancel
          </button>
          {shown.report.names.length > 0 && (
            <button type="button" disabled={busy} onClick={() => add(shown.content)} className={BUTTON}>
              Add {shown.report.names.length} rule(s)
            </button>
          )}
        </div>
      )}
    </div>
  );
}
