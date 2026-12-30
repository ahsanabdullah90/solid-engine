import React, { useState } from "react";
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
}

const IMAGE_EXTS = [".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"];

function getExt(name: string): string {
  const idx = name.lastIndexOf(".");
  return idx >= 0 ? name.slice(idx).toLowerCase() : "";
}

export default function SideBySideDiffModal({ left, right, onClose, onKeepCanonical }: Props) {
  const ext = getExt(left.filename);
  const isImage = IMAGE_EXTS.includes(ext);
  const isPdf = ext === ".pdf";

  const [mode, setMode] = useState<"side" | "diff">(isImage || isPdf ? "side" : "diff");
  const [busy, setBusy] = useState(false);
  const [keepError, setError] = useState<string | null>(null);

  // Images and PDFs are shown by the browser itself. Nothing is kept after the window closes.
  const textual = !isImage && !isPdf;
  const diffQuery = useQuery({
    queryKey: ["duplicates", "diff", left.asset_id, right.asset_id],
    queryFn: () => api.diffAssets(left.asset_id, right.asset_id),
    enabled: textual,
    gcTime: 0,
  });
  const leftPreview = useQuery({
    queryKey: ["duplicates", "preview", left.asset_id],
    queryFn: () => api.previewAssetText(left.asset_id),
    enabled: textual,
    gcTime: 0,
  });
  const rightPreview = useQuery({
    queryKey: ["duplicates", "preview", right.asset_id],
    queryFn: () => api.previewAssetText(right.asset_id),
    enabled: textual,
    gcTime: 0,
  });
  const diff = diffQuery.data;
  const leftText = leftPreview.data ?? "";
  const rightText = rightPreview.data ?? "";
  const previewError = leftPreview.error ?? rightPreview.error;
  const error = keepError ?? (previewError ? String(previewError) : null);

  const handleKeep = async (keepId: string) => {
    if (!onKeepCanonical) return;
    setBusy(true);
    setError(null);
    try {
      await onKeepCanonical(keepId);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-xs">
      <div className="flex max-h-[90vh] w-full max-w-6xl flex-col overflow-hidden rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
          <div>
            <h2 className="text-base font-semibold text-white">Side-by-Side Visual &amp; Diff Inspector</h2>
            <p className="text-xs text-slate-400">Verify contents before moving redundant copies to .solid_quarantine/</p>
          </div>
          <div className="flex items-center gap-2">
            {!isImage && !isPdf && (
              <div className="flex rounded-lg border border-slate-700 bg-slate-950 p-0.5 text-xs">
                <button
                  onClick={() => setMode("diff")}
                  className={`inline-flex items-center gap-1 rounded px-2.5 py-1 ${
                    mode === "diff" ? "bg-sky-600 text-white" : "text-slate-300"
                  }`}
                >
                  <FileDiff className="h-3.5 w-3.5" /> Unified Diff
                </button>
                <button
                  onClick={() => setMode("side")}
                  className={`inline-flex items-center gap-1 rounded px-2.5 py-1 ${
                    mode === "side" ? "bg-sky-600 text-white" : "text-slate-300"
                  }`}
                >
                  <Columns2 className="h-3.5 w-3.5" /> Side-by-Side
                </button>
              </div>
            )}
            <button onClick={onClose} className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white">
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-auto p-5">
          {error && (
            <div className="mb-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
              {error}
            </div>
          )}
          {mode === "diff" && diff ? (
            <div className="space-y-3">
              <div className="flex gap-3 text-xs">
                <span className="rounded-sm bg-emerald-500/15 px-2 py-0.5 text-emerald-300">+{diff.added_lines} added</span>
                <span className="rounded-sm bg-rose-500/15 px-2 py-0.5 text-rose-300">-{diff.removed_lines} removed</span>
              </div>
              <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-950 p-4 font-mono text-xs leading-5">
                {diff.lines.length === 0 ? (
                  <span className="text-slate-400">Extracted text is identical.</span>
                ) : (
                  diff.lines.map((line, i) => (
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
                  ))
                )}
              </pre>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {[
                { label: "File A (Left)", item: left, text: leftText },
                { label: "File B (Right)", item: right, text: rightText },
              ].map(({ label, item, text }) => (
                <div key={item.asset_id} className="flex flex-col rounded-xl border border-slate-800 bg-slate-950">
                  <div className="border-b border-slate-800 px-3.5 py-2 text-xs">
                    <div className="font-medium text-white">{label}: {item.filename}</div>
                    <div className="truncate text-slate-500"><PathText value={item.full_path} /></div>
                  </div>
                  <div className="flex-1 p-3">
                    {isImage ? (
                      <img
                        src={`/api/assets/${item.asset_id}/preview`}
                        alt={item.filename}
                        className="mx-auto max-h-[52vh] rounded-lg object-contain"
                      />
                    ) : isPdf ? (
                      <iframe
                        src={`/api/assets/${item.asset_id}/preview`}
                        title={item.filename}
                        className="h-[55vh] w-full rounded-lg bg-white"
                      />
                    ) : (
                      <pre className="max-h-[55vh] overflow-auto whitespace-pre-wrap font-mono text-xs text-slate-300">
                        {text || "Loading preview..."}
                      </pre>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Footer Actions */}
        {!onKeepCanonical && (
          <div className="border-t border-slate-800 px-5 py-3 text-right text-xs text-slate-400">
            This group has more than two files. Choose the one to keep in the list.
          </div>
        )}
        {onKeepCanonical && (
          <div className="flex flex-wrap items-center justify-end gap-3 border-t border-slate-800 px-5 py-3">
            <button
              disabled={busy}
              onClick={() => handleKeep(left.asset_id)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
            >
              <Check className="h-4 w-4" /> Keep Left &amp; Quarantine Right
            </button>
            <button
              disabled={busy}
              onClick={() => handleKeep(right.asset_id)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
            >
              <Check className="h-4 w-4" /> Keep Right &amp; Quarantine Left
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
