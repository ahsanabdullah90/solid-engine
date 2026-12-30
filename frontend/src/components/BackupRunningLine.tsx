import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";

import { api } from "../api/client";

/** Says that a backup runs, since when and how far it is. Calls `onEnd` when it is over. */
export default function BackupRunningLine({ onEnd }: { onEnd: () => void }) {
  const running = useQuery({
    queryKey: ["backup", "running"],
    queryFn: () => api.backupRunning(),
    refetchInterval: (query) => (query.state.data?.running ? 5000 : 30000),
    gcTime: 0,
  }).data?.running;

  const was = useRef(false);
  useEffect(() => {
    if (was.current && !running) onEnd();
    was.current = !!running;
  }, [running, onEnd]);

  if (!running) return null;
  const far =
    running.percent === null
      ? "How far it is shows for versioned backups once the files are counted."
      : `${running.percent}% done (${running.files_done ?? 0} of ${running.total_files ?? 0} files).`;
  return (
    <div role="status" className="rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-4 py-2 text-sm text-indigo-200">
      A backup is running{running.since ? ` since ${new Date(running.since).toLocaleString()}` : ""}. {far} You can
      go on working. If the app is closed, the next backup starts again and reuses part of what was already stored.
    </div>
  );
}
