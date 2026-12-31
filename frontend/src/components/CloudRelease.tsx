import { useState } from "react";
import { api, type Asset } from "../api/client";

/** On the row of a file filed out of an intake folder: end "stays private" for this one file, or
 *  take that back. Never for several files at once. */
export function CloudRelease({ asset, onDone }: { asset: Asset; onDone: () => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!asset.cloud_release) return null;

  const run = async (step: (id: string) => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await step(asset.id);
      setAsking(false);
      onDone();
    } catch (err) {
      setAsking(false);
      setError(err instanceof Error ? err.message : "It could not be changed.");
    } finally {
      setBusy(false);
    }
  };
  const button = "text-[11px] underline text-slate-300 hover:text-white disabled:opacity-50";
  return (
    <div className="max-w-md text-[11px]">
      {asset.cloud_release === "kept" && (
        <span className="text-slate-400">Stays private: it came from an intake folder.</span>
      )}
      {asset.cloud_release === "allow" && (
        <button type="button" className={button} disabled={busy} onClick={() => setAsking(true)}>
          Stop keeping this file private
        </button>
      )}
      {asset.cloud_release === "private_again" && (
        <>
          <button type="button" className={button} disabled={busy} onClick={() => run(api.keepFilePrivate)}>
            Make private again
          </button>
          <span className="ml-1 text-slate-500">What was already sent cannot be taken back.</span>
        </>
      )}
      {error && <div className="text-amber-300">{error}</div>}
      {asking && (
        <div
          role="alertdialog"
          aria-modal="true"
          aria-label="Stop keeping this file private"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
          onKeyDown={(e) => e.key === "Escape" && setAsking(false)}
        >
          <div className="max-w-md rounded-xl border border-white/10 bg-slate-900 p-4 text-left text-xs text-slate-200">
            <p>
              <strong>{asset.filename}</strong> will be treated like any file in{" "}
              <strong>{asset.cloud_release_folder}</strong>. Its text and the file itself can then be sent to a
              cloud AI and uploaded to your cloud storage, also automatically. What has been sent cannot be taken
              back.
            </p>
            <div className="mt-3 flex justify-end gap-2">
              <button
                type="button"
                autoFocus
                onClick={() => setAsking(false)}
                className="rounded-lg bg-indigo-600 px-3 py-1.5 text-white"
              >
                Keep private
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => run(api.allowCloudForFile)}
                className="rounded-lg border border-white/20 px-3 py-1.5 disabled:opacity-50"
              >
                Allow cloud for this file
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
