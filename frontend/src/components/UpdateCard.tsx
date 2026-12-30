import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, errorMessage } from "../api/client";

const FIELD = "w-full rounded-xl border border-white/10 bg-black/30 px-3 py-1.5 text-xs text-slate-200";
const BUTTON =
  "rounded-xl border border-white/10 bg-white/4 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/8 disabled:opacity-50";

/** Updating the installed app from a file the person has. Hidden where that is not possible. */
export default function UpdateCard() {
  const status = useQuery({ queryKey: ["system", "update"], queryFn: () => api.updateStatus(), gcTime: 0 });
  const [picked, setPicked] = useState<string | null>(null);
  const [sha256, setSha256] = useState("");
  // The app knows which file: only the one chosen in its own window.
  const request = { sha256 };
  const pick = useMutation({
    mutationFn: () => api.pickUpdateFile(),
    onSuccess: ({ path: chosen }) => chosen && change(chosen, sha256),
  });
  const check = useMutation({ mutationFn: () => api.checkUpdate(request) });
  const start = useMutation({ mutationFn: () => api.startUpdate(request) });

  // What was looked at is only shown for the file and fingerprint it was about.
  function change(nextPath: string | null, nextSha: string) {
    setPicked(nextPath);
    setSha256(nextSha);
    check.reset();
    start.reset();
  }

  if (!status.data?.available) return null;

  const path = picked ?? status.data.chosen ?? "";
  const about = check.data;
  const last = status.data.last;
  const failure = start.error ?? check.error ?? pick.error;
  const locked = check.isPending || start.isPending || start.isSuccess;

  return (
    <div className="surface-card space-y-3 rounded-2xl p-5">
      <h2 className="font-display text-sm font-bold text-white">Update (this is version {status.data.version})</h2>
      {last && (
        <p className={`whitespace-pre-line text-xs ${last.ok ? "text-emerald-300" : "text-amber-300"}`}>{last.text}</p>
      )}
      <p className="text-xs text-slate-400">
        Choose an update file you already have and give its fingerprint (SHA-256). Nothing is downloaded.
      </p>
      <div className="flex gap-2">
        <input
          aria-label="Update file"
          placeholder="Update file (.nupkg)"
          className={FIELD}
          value={path}
          readOnly
        />
        <button type="button" className={BUTTON} disabled={locked || pick.isPending} onClick={() => pick.mutate()}>
          Browse
        </button>
      </div>
      <input
        aria-label="Fingerprint"
        placeholder="Fingerprint, 64 letters and numbers"
        className={`${FIELD} font-mono`}
        value={sha256}
        disabled={locked}
        onChange={(e) => change(picked, e.target.value.trim())}
      />
      <button type="button" className={BUTTON} disabled={locked || !path || sha256.length !== 64} onClick={() => check.mutate()}>
        {check.isPending ? "Looking..." : "Look at the file"}
      </button>
      {failure && <p className="text-xs text-rose-300">{errorMessage(failure)}</p>}
      {about && (
        <div className="space-y-2 rounded-xl border border-white/10 p-3 text-xs text-slate-300">
          <p className="font-semibold text-white">
            Version {about.old} to {about.new} ({about.size_mb} MB)
          </p>
          {about.releases.map((release) => (
            <div key={release.version}>
              <p>
                What version {release.version} is about ({release.date}):
              </p>
              <ul className="list-disc pl-5">
                {release.lines.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </div>
          ))}
          <p>{about.database_changes ? "The database changes." : "The database does not change."}</p>
          <p>
            The app stops, a copy of the database is made, and it starts again by itself. If the new version does not
            start, you get this version and your data back.
          </p>
          <button type="button" className={BUTTON} disabled={locked} onClick={() => start.mutate()}>
            Update now
          </button>
        </div>
      )}
      {start.isSuccess && (
        <p role="status" className="text-xs text-sky-200">
          Solid Engine is stopping to update. This page stops answering; open the app again when it has started.
        </p>
      )}
    </div>
  );
}
