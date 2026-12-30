import { useState } from "react";
import { api } from "../api/client";

type Preview = Awaited<ReturnType<typeof api.previewSettingsFile>>;

/** Shows what another computer's settings file would change here, and takes what is ticked. */
export default function SettingsFileRead() {
  const [content, setContent] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await work();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The file could not be read.");
    } finally {
      setBusy(false);
    }
  };

  const look = async (text: string) => {
    setPreview(await api.previewSettingsFile(text));
    setTicked(new Set()); // nothing is ticked beforehand
  };

  const choose = (file: File | undefined) => {
    if (!file) return;
    setPreview(null);
    void run(async () => {
      if (file.size > 1_000_000) throw new Error("A settings file is at most 1 MB.");
      const text = await file.text();
      setContent(text);
      await look(text);
    });
  };

  // A line that needs another one (a rule its new project) ticks it too; unticking takes both.
  const tick = (id: string, on: boolean) => {
    if (!preview) return;
    const next = new Set(ticked);
    const byId = new Map(preview.changes.map((c) => [c.id, c]));
    const add = (one: string) => {
      next.add(one);
      byId.get(one)?.needs.forEach(add);
    };
    const drop = (one: string) => {
      next.delete(one);
      preview.changes.filter((c) => c.needs.includes(one) && next.has(c.id)).forEach((c) => drop(c.id));
    };
    if (on) add(id);
    else drop(id);
    setTicked(next);
  };

  const take = () =>
    run(async () => {
      if (!preview) return;
      const done = await api.takeFromSettingsFile(content, preview.token, [...ticked]);
      await look(content);
      setMessage(`Taken: ${done.taken}.`);
    });

  const sections = [...new Set(preview?.changes.map((c) => c.section))];

  return (
    <div className="space-y-2 border-t border-white/10 pt-3">
      <label className="block text-xs text-slate-300">
        Read a settings file from another computer
        <input
          type="file"
          accept=".json"
          disabled={busy}
          onChange={(e) => {
            choose(e.target.files?.[0]);
            e.target.value = "";
          }}
          className="mt-1 block text-xs text-slate-400"
        />
      </label>
      <p className="text-xs text-slate-400">
        Nothing changes until you tick lines and press Take. Nothing is deleted.
      </p>
      {error && <p role="alert" className="text-xs text-rose-300">{error}</p>}
      {message && <p className="text-xs text-emerald-300">{message}</p>}
      {preview && (
        <div className="space-y-2 text-xs text-slate-200">
          {preview.changes.length === 0 && <p>Nothing in this file would change anything here.</p>}
          {sections.map((section) => (
            <fieldset key={section}>
              <legend className="font-semibold text-white">{section}</legend>
              {preview.changes
                .filter((c) => c.section === section)
                .map((c) => (
                  <div key={c.id}>
                    <label className="flex items-start gap-2 py-0.5">
                      <input type="checkbox" checked={ticked.has(c.id)} onChange={(e) => tick(c.id, e.target.checked)} />
                      <span>{c.title}</span>
                    </label>
                    {c.details.map((d) => (
                      <p key={d.what} className="whitespace-pre-wrap break-words pl-6 text-slate-400">
                        {d.what}: {d.yours && <>yours “{d.yours}”, </>}theirs “{d.theirs}”
                      </p>
                    ))}
                    {c.warning && <p className="pl-6 text-amber-300">{c.warning}</p>}
                  </div>
                ))}
            </fieldset>
          ))}
          {preview.notes.length > 0 && (
            <div className="text-slate-400">
              <p>Not offered:</p>
              <ul className="list-disc pl-5">
                {preview.notes.map((note, i) => (
                  <li key={i}>
                    {note.name}: {note.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {preview.changes.length > 0 && (
            <button
              type="button"
              disabled={busy || ticked.size === 0}
              onClick={() => void take()}
              className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              Take the ticked ({ticked.size})
            </button>
          )}
        </div>
      )}
    </div>
  );
}
