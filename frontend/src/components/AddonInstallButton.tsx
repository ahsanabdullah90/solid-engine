import React, { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { api } from "../api/client";

/** Downloads an optional add-on after the user confirms its size, then shows progress. */
export default function AddonInstallButton({ addon, onInstalled }: { addon: string; onInstalled: () => void }) {
  const queryClient = useQueryClient();
  const key = ["system", "addons", addon] as const;
  // Also shows the progress of an install that is already running (page reopened). While the
  // API restarts, a failed question keeps the last answer and the next one is still asked.
  const { data: status } = useQuery({
    queryKey: key,
    queryFn: () => api.addon(addon),
    refetchInterval: (query) => (query.state.data?.state === "installing" ? 3000 : false),
    refetchIntervalInBackground: true,
  });
  const [starting, setStarting] = useState(false); // set at once, so a second click does nothing
  const watching = useRef(false); // an install this button has seen or started

  const install = useMutation({
    mutationFn: async () => {
      const current = await api.addon(addon);
      const what = current.downloads.join(" and ");
      const agreed = window.confirm(
        `Download ${what} (about ${current.download_mb} MB) from the internet? ` +
          "Nothing from your files is sent. This can take several minutes."
      );
      return agreed ? api.installAddon(addon) : null;
    },
    onSuccess: async (started) => {
      if (!started) return;
      watching.current = true;
      // A question asked before the install started must not put "idle" back.
      await queryClient.cancelQueries({ queryKey: key });
      queryClient.setQueryData(key, started);
    },
    onSettled: () => setStarting(false),
  });

  const stop = useMutation({
    mutationFn: () => api.stopAddon(addon),
    onSuccess: async (stopping) => {
      await queryClient.cancelQueries({ queryKey: key });
      queryClient.setQueryData(key, stopping);
    },
  });

  const state = status?.state;
  useEffect(() => {
    if (state === "installing") watching.current = true;
    if (state === "done" && watching.current) {
      watching.current = false;
      onInstalled();
    }
  }, [state]);

  const installing = state === "installing";
  const failure = install.error ?? stop.error;
  const error = failure ? String(failure) : null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-3 text-xs">
      <button
        type="button"
        disabled={starting || installing}
        onClick={() => {
          setStarting(true);
          install.mutate();
        }}
        className="flex items-center gap-2 rounded-xl border border-sky-400/30 bg-sky-500/10 px-3 py-1.5 font-medium text-sky-200 hover:bg-sky-500/20 disabled:opacity-50"
      >
        <Download className={`h-3.5 w-3.5 ${installing ? "animate-pulse" : ""}`} />
        {installing ? "Installing..." : status?.state === "failed" ? "Try again" : "Install"}
      </button>
      {installing && (
        <button
          type="button"
          disabled={stop.isPending}
          onClick={() => stop.mutate()}
          className="rounded-xl border border-white/10 px-3 py-1.5 text-slate-300 hover:bg-white/5 disabled:opacity-50"
        >
          Stop
        </button>
      )}
      {installing && <span className="text-slate-300">{status?.step}</span>}
      {status?.state === "failed" && <span className="text-rose-300">{status.error}</span>}
      {error && <span className="text-rose-300">{error}</span>}
    </div>
  );
}
