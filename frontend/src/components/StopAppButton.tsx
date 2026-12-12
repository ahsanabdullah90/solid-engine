import React, { useEffect, useState } from "react";
import { Power } from "lucide-react";
import { api } from "../api/client";

/** Shuts the whole app down. Hidden unless the launcher started it. */
export default function StopAppButton() {
  const [available, setAvailable] = useState(false);
  const [busy, setBusy] = useState(false);
  const [stopped, setStopped] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .stopStatus()
      .then((s) => setAvailable(s.available))
      .catch(() => setAvailable(false));
  }, []);

  const handleStop = async () => {
    if (!window.confirm("Stop Solid Engine? Watching and sorting pause until you start it again.")) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.stopApp();
      setStopped(true);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  if (!available) return null;

  return (
    <>
      {error && <span className="text-xs text-rose-300">{error}</span>}
      <button
        type="button"
        disabled={busy || stopped}
        onClick={handleStop}
        className="flex items-center gap-2 rounded-xl border border-rose-400/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-500/20 disabled:opacity-50"
      >
        <Power className="h-3.5 w-3.5" /> Stop app
      </button>
      {stopped && (
        <div
          role="alert"
          className="fixed inset-0 z-[100] flex flex-col items-center justify-center gap-2 bg-[#05070b] p-6 text-center"
        >
          <h2 className="font-display text-xl font-bold text-white">Solid Engine has stopped</h2>
          <p className="text-sm text-slate-400">
            You can close this window. Start it again from the Solid Engine shortcut on your desktop.
          </p>
        </div>
      )}
    </>
  );
}
