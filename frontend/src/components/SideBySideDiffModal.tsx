import { useState } from "react";
import PathText from "./PathText";
import { useQuery } from "@tanstack/react-query";
import { Check, Columns2, FileDiff, X } from "lucide-react";
import { api, DiffPayload, errorMessage } from "../api/client";

export interface PreviewAssetRef {
  asset_id: string;
  filename: string;
  full_path: string;
  size_bytes: number;
}

interface Props {
  left: PreviewAssetRef;
  right: PreviewAssetRef;
  onClose: () => void;
  onKeepCanonical?: (keepAssetId: string) => Promise<void> | void;
  onKeepBoth?: () => Promise<void> | void;
}

type Kind = "picture" | "pdf" | "text";

const IMAGE_EXTS = [".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"];

/** Each side is shown by its own kind, never by the other side's. */
function kindOf(name: string): Kind {
  const idx = name.lastIndexOf(".");
  const ext = idx >= 0 ? name.slice(idx).toLowerCase() : "";
  return IMAGE_EXTS.includes(ext) ? "picture" : ext === ".pdf" ? "pdf" : "text";
}

function Differences({ diff }: { diff: DiffPayload }) {
  const nothing = !diff.left.text.trim() && !diff.right.text.trim();
  return (
    <div className="space-y-3">
      {(["left", "right"] as const).map((side) =>
        diff[side].notes.map((note) => (
          <p key={side + note} className="text-xs text-amber-300">
            {side === "left" ? "Left file" : "Right file"}: {note}
          </p>
        ))
      )}
      {diff.lines.length === 0 ? (
        <p className="text-xs text-slate-300">
          {diff.identical
            ? "The text of both files is the same."
            : nothing
              ? "There is no text to compare."
              : "What could be read is the same. Not all of both files was read, so they may still differ."}
        </p>
      ) : (
        <>
          <div className="flex flex-wrap gap-3 text-xs">
            <span className="rounded-sm bg-rose-500/15 px-2 py-0.5 text-rose-300">- {diff.removed_lines} only in the left file</span>
            <span className="rounded-sm bg-emerald-500/15 px-2 py-0.5 text-emerald-300">+ {diff.added_lines} only in the right file</span>
          </div>
          {diff.cut && <p className="text-xs text-amber-300">Only the first differences are listed. There are more.</p>}
          <pre className="whitespace-pre-wrap rounded-xl border border-slate-800 bg-slate-950 p-4 font-mono text-xs leading-5">
            {diff.lines.map((line, i) => (
              <div
                key={i}
                className={
                  line.startsWith("+") && !line.startsWith("+++")
                    ? "bg-emerald-500/15 text-emerald-200"
                    : line.startsWith("-") && !line.startsWith("---")
                    ? "bg-rose-500/15 text-rose-200"
                    : line.startsWith("@@")
                    ? "text-sky-400"
                    : "text-slate-300"
                }
              >
                {line}
              </div>
            ))}
          </pre>
        </>
      )}
    </div>
  );
}

export default function SideBySideDiffModal({ left, right, onClose, onKeepCanonical, onKeepBoth }: Props) {
  const kinds = [kindOf(left.filename), kindOf(right.filename)];
  const comparable = !kinds.every((kind) => kind === "picture");

  const [mode, setMode] = useState<"side" | "diff">(kinds.every((kind) => kind === "text") ? "diff" : "side");
  const [busy, setBusy] = useState(false);
  const [keepError, setError] = useState<string | null>(null);
  const [broken, setBroken] = useState<string[]>([]);

  // Pictures and PDFs are shown by the browser itself; the text is read on this computer.
  const diffQuery = useQuery({
    queryKey: ["duplicates", "diff", left.asset_id, right.asset_id],
    queryFn: () => api.diffAssets(left.asset_id, right.asset_id),
    enabled: comparable,
    gcTime: 0,
  });
  const diff = diffQuery.data;
  const error = keepError ?? (diffQuery.error ? errorMessage(diffQuery.error) : null);

  const act = async (fn: () => Promise<void> | void) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const tab = (value: "side" | "diff", label: string, icon: React.ReactNode) => (
    <button
      type="button"
      onClick={() => setMode(value)}
      className={`inline-flex items-center gap-1 rounded px-2.5 py-1 ${mode === value ? "bg-sky-600 text-white" : "text-slate-300"}`}
    >
      {icon} {label}
    </button>
  );

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-xs">
      <div className="flex max-h-[90vh] w-full max-w-6xl flex-col overflow-hidden rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
          <div>
            <h2 className="text-base font-semibold text-white">Compare two files</h2>
            <p className="text-xs text-slate-400">Look at both before one is put in Quarantine. It can be restored from there.</p>
          </div>
          <div className="flex items-center gap-2">
            {comparable && (
              <div className="flex rounded-lg border border-slate-700 bg-slate-950 p-0.5 text-xs">
                {tab("diff", "What is different", <FileDiff className="h-3.5 w-3.5" />)}
                {tab("side", "Side by side", <Columns2 className="h-3.5 w-3.5" />)}
              </div>
            )}
            <button aria-label="Close" onClick={onClose} className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white">
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-auto p-5">
          {error && (
            <div role="alert" className="mb-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
              {error}
            </div>
          )}
          {diffQuery.isLoading && <p className="mb-3 text-xs text-slate-400">Reading both files…</p>}
          {mode === "diff" ? (
            diff && <Differences diff={diff} />
          ) : (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {[
                { label: "Left file", item: left, kind: kinds[0], read: diff?.left },
                { label: "Right file", item: right, kind: kinds[1], read: diff?.right },
              ].map(({ label, item, kind, read }) => (
                <div key={item.asset_id} className="flex flex-col rounded-xl border border-slate-800 bg-slate-950">
                  <div className="border-b border-slate-800 px-3.5 py-2 text-xs">
                    <div className="font-medium text-white">{label}: {item.filename}</div>
                    <div className="truncate text-slate-500"><PathText value={item.full_path} /></div>
                    {kind === "text" && read?.notes.map((note) => (
                      <div key={note} className="text-amber-300">{note}</div>
                    ))}
                  </div>
                  <div className="flex-1 p-3">
                    {broken.includes(item.asset_id) ? (
                      <p className="text-xs text-amber-300">This picture could not be shown. The file may be damaged or gone.</p>
                    ) : kind === "picture" ? (
                      <img
                        src={`/api/assets/${item.asset_id}/preview`}
                        alt={item.filename}
                        onError={() => setBroken((ids) => [...ids, item.asset_id])}
                        className="mx-auto max-h-[52vh] rounded-lg object-contain"
                      />
                    ) : kind === "pdf" ? (
                      <iframe
                        src={`/api/assets/${item.asset_id}/preview`}
                        title={item.filename}
                        className="h-[55vh] w-full rounded-lg bg-white"
                      />
                    ) : (
                      <pre className="max-h-[55vh] overflow-auto whitespace-pre-wrap font-mono text-xs text-slate-300">
                        {read?.text}
                      </pre>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {!onKeepCanonical && (
          <div className="border-t border-slate-800 px-5 py-3 text-right text-xs text-slate-400">
            This group has more than two files. Choose the one to keep in the list.
          </div>
        )}
        {onKeepCanonical && (
          <div className="flex flex-wrap items-center justify-end gap-3 border-t border-slate-800 px-5 py-3">
            {onKeepBoth && (
              <button
                type="button"
                disabled={busy}
                onClick={() => act(onKeepBoth)}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
              >
                <Check className="h-4 w-4" /> Keep both
              </button>
            )}
            {(
              [
                ["left", left, "right"],
                ["right", right, "left"],
              ] as const
            ).map(([side, item, other]) => (
              <button
                key={side}
                type="button"
                disabled={busy}
                onClick={() => act(() => onKeepCanonical(item.asset_id))}
                className="rounded-lg border border-slate-600 px-3.5 py-2 text-left text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-50"
              >
                <span className="font-medium">Keep the {side} file</span> ({item.filename}); the {other} one goes to
                Quarantine and can be restored
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
