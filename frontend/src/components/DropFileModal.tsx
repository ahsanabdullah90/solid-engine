import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Upload, X } from "lucide-react";
import { api, errorMessage } from "../api/client";
import { rootsQuery } from "../api/queries";

/** "Drop a file": copies real files into a watched folder (never overwriting) so the pipeline ingests them. */
export default function DropFileModal({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone?: () => void }) {
  const list = useQuery({ ...rootsQuery, enabled: open });
  const roots = (list.data ?? []).filter((x) => x.enabled);
  const [chosen, setChosen] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState<string[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  // Once chosen, the destination never changes by itself: if that folder goes, none is chosen.
  const rootId = roots.some((x) => x.id === chosen) ? chosen : "";
  const first = roots[0]?.id;

  useEffect(() => {
    if (!open) return;
    setFiles([]);
    setLog([]);
    setChosen("");
  }, [open]);

  useEffect(() => {
    if (open && first) setChosen((current) => current || first);
  }, [open, first]);

  if (!open) return null;

  const upload = async () => {
    if (!rootId || files.length === 0) return;
    setBusy(true);
    const lines: string[] = [];
    for (const f of files) {
      try {
        const r = await api.dropFile(rootId, f);
        lines.push(`✓ ${f.name} saved as ${r.filename} (${r.ingest.status.replace(/_/g, " ")})`);
      } catch (err) {
        lines.push(`✗ ${f.name}: ${errorMessage(err)}`);
      }
      setLog([...lines]);
    }
    setFiles([]);
    setBusy(false);
    onDone?.();
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-black/70 backdrop-blur-xs" onClick={() => !busy && onClose()} />
      <div className="relative w-full max-w-lg rounded-2xl border border-white/10 bg-[#0a0e17] p-5 shadow-2xl">
        <div className="flex items-center justify-between">
          <h2 className="flex items-center gap-2 font-display text-sm font-bold text-white">
            <Upload className="h-4 w-4 text-violet-400" /> Drop Files into a Watched Folder
          </h2>
          <button type="button" disabled={busy} onClick={onClose} aria-label="Close" className="rounded-sm p-1 text-slate-400 hover:text-white">
            <X className="h-4 w-4" />
          </button>
        </div>

        {list.isError && (
          <p role="alert" className="mt-4 text-xs text-rose-300">
            Could not load your folders ({errorMessage(list.error)}).
          </p>
        )}
        {!list.data ? (
          !list.isError && <p className="mt-4 text-xs text-slate-400">Loading your folders…</p>
        ) : roots.length === 0 ? (
          <p className="mt-4 text-xs text-slate-400">Add or resume a watched folder first (Command Center → Watched Folders).</p>
        ) : (
          <>
            <label className="mt-4 block text-[11px] text-slate-400">
              Destination
              <select
                value={rootId}
                onChange={(e) => setChosen(e.target.value)}
                className="mt-1 w-full rounded-xl border border-white/10 bg-white/4 px-3 py-2 text-xs text-slate-100"
              >
                {!rootId && <option value="">Choose a folder</option>}
                {roots.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} — {r.root_path}
                  </option>
                ))}
              </select>
            </label>

            <div
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragging(false);
                setFiles(Array.from(e.dataTransfer.files));
              }}
              onClick={() => inputRef.current?.click()}
              className={`mt-3 flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed p-6 text-xs transition ${
                dragging ? "border-violet-400 bg-violet-500/10 text-violet-200" : "border-white/15 text-slate-400 hover:border-white/30"
              }`}
            >
              <Upload className="mb-2 h-5 w-5" />
              {files.length ? `${files.length} file(s) ready: ${files.map((f) => f.name).join(", ")}` : "Drag files here or click to choose"}
              <input
                ref={inputRef}
                type="file"
                multiple
                className="hidden"
                onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
              />
            </div>
            <p className="mt-2 text-[10px] text-slate-500">Existing files are never overwritten: a clashing name gets a _1, _2… suffix.</p>

            <div className="mt-3 flex justify-end">
              <button
                type="button"
                disabled={busy || files.length === 0 || !rootId}
                onClick={upload}
                className="rounded-xl bg-linear-to-r/srgb from-violet-600 to-indigo-600 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
              >
                {busy ? "Uploading…" : "Copy & Ingest"}
              </button>
            </div>
          </>
        )}

        {log.length > 0 && (
          <ul className="mt-3 space-y-0.5 font-mono text-[10px] text-slate-300">
            {log.map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
