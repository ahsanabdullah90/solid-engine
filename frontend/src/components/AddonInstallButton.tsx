import React, { useEffect, useRef, useState } from "react";
import { Download } from "lucide-react";
import { AddonStatus, api } from "../api/client";

/** Downloads an optional add-on after the user confirms its size, then shows progress. */
export default function AddonInstallButton({ addon, onInstalled }: { addon: string; onInstalled: () => void }) {
  const [status, setStatus] = useState<AddonStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const timer = useRef<number | null>(null);
  // Answers can arrive out of order: each question is numbered and an older answer is dropped.
  const asked = useRef(0);
  const shown = useRef(0);

  /** The state the add-on answered with, or null when a newer answer is already on screen. */
  const show = async (question: Promise<AddonStatus>) => {
    const number = ++asked.current;
    const answer = await question;
    if (number <= shown.current) return null;
    shown.current = number;
    setStatus(answer);
    return answer;
  };

  const stopPolling = () => {
    if (timer.current !== null) window.clearInterval(timer.current);
    timer.current = null;
  };

  const poll = () => {
    stopPolling();
    timer.current = window.setInterval(async () => {
      try {
        const next = await show(api.addon(addon));
        if (next && next.state !== "installing") {
          stopPolling();
          if (next.state === "done") onInstalled();
        }
      } catch {
        // API restarting: keep waiting.
      }
    }, 3000);
  };

  useEffect(() => {
    // Resume showing progress if an install is already running (page reopened).
    show(api.addon(addon))
      .then((s) => {
        if (s?.state === "installing") poll();
      })
      .catch(() => undefined);
    return () => {
      shown.current = asked.current; // nothing still on its way counts after this
      stopPolling();
    };
  }, [addon]);

  const install = async () => {
    setError(null);
    setStarting(true);
    try {
      const current = await api.addon(addon);
      const what = current.downloads.join(" and ");
      if (
        !window.confirm(
          `Download ${what} (about ${current.download_mb} MB) from the internet? ` +
            "Nothing from your files is sent. This can take several minutes."
        )
      ) {
        return;
      }
      if (await show(api.installAddon(addon))) poll();
    } catch (e) {
      setError(String(e));
    } finally {
      setStarting(false);
    }
  };

  const installing = status?.state === "installing";
  return (
    <div className="mt-2 flex flex-wrap items-center gap-3 text-xs">
      <button
        type="button"
        disabled={starting || installing}
        onClick={install}
        className="flex items-center gap-2 rounded-xl border border-sky-400/30 bg-sky-500/10 px-3 py-1.5 font-medium text-sky-200 hover:bg-sky-500/20 disabled:opacity-50"
      >
        <Download className={`h-3.5 w-3.5 ${installing ? "animate-pulse" : ""}`} />
        {installing ? "Installing..." : status?.state === "failed" ? "Try again" : "Install"}
      </button>
      {installing && <span className="text-slate-300">{status?.step}</span>}
      {status?.state === "failed" && <span className="text-rose-300">{status.error}</span>}
      {error && <span className="text-rose-300">{error}</span>}
    </div>
  );
}
