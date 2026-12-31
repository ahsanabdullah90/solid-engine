import { useQuery } from "@tanstack/react-query";

import { api } from "../api/client";

/** A warning on every page, with no way to close it, until a backup has been verified again. */
export default function BackupOverdueBanner({ onOpenBackups }: { onOpenBackups: () => void }) {
  const health = useQuery({
    queryKey: ["backup", "health"],
    queryFn: () => api.backupHealth(),
    refetchInterval: 60_000,
    retry: false,
  }).data;

  if (!health?.overdue && !health?.damaged && !health?.drill_stuck) return null;
  return (
    <div role="alert" className="rounded-xl border border-rose-400/50 bg-rose-500/15 px-4 py-3 text-sm text-rose-100">
      {health.damaged ? (
        <strong>The last check found damage in your backup.</strong>
      ) : !health.overdue ? (
        <strong>The restore test has not been possible for four weeks. Treat your backup as not verified.</strong>
      ) : (
        <>
          <strong>No verified backup for 7 days.</strong>{" "}
          {health.last_verified_at
            ? `The last one is from ${new Date(health.last_verified_at).toLocaleString()}.`
            : "No backup has been verified yet."}{" "}
          A backup counts once it was checked or a restore test passed.
        </>
      )}{" "}
      <button type="button" className="underline" onClick={onOpenBackups}>
        Open Backups
      </button>
    </div>
  );
}
