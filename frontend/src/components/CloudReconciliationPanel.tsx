import React, { useEffect, useRef, useState } from "react";
import PathText from "./PathText";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, CloudSyncState, errorMessage, formatBytes } from "../api/client";
import { filesMoved } from "../api/liveEvents";
import { rootsQuery } from "../api/queries";

type SyncState = "ALL" | CloudSyncState;

// Neither key is in a live group (api/liveEvents.ts): the status runs rclone, so these are asked
// when the screen is opened, when its inputs change and after its own actions, never on an event.
const STATUS = ["cloud-status"] as const;
const RECORDS = ["cloud-records"] as const;

const size = (bytes: number | null | undefined) => formatBytes(Math.max(0, bytes ?? 0));

type Moved = NonNullable<Awaited<ReturnType<typeof api.cloudStatus>>["moved"]>;

/** Before any upload from a computer whose database came from another one. */
function MovedNote({ moved }: { moved: Moved }) {
  const of = (part: Moved["not_there"]) => `${part.files} files (${size(part.bytes)})`;
  return (
    <div className="mt-3 rounded-lg border border-amber-800/50 bg-amber-950/30 p-3 text-xs text-slate-300">
      <p>This database came from another computer. Uploads from here go to a new place in the cloud.</p>
      <p>Already in the cloud from before: {of(moved.already_there)}. Nothing is sent for them, and no space is freed on them.</p>
      <p>Not in the cloud: {of(moved.not_there)}. Cannot be compared, so sent again if uploaded: {of(moved.no_checksum)}.</p>
      {!moved.old_place_listed && (
        <p className="text-amber-300">The listing holds nothing from the other computer's place. Check the subfolder above before you upload.</p>
      )}
    </div>
  );
}

const BADGE_STYLES: Record<string, string> = {
  SYNCED_VERIFIED: "bg-emerald-500/20 text-emerald-300",
  NEEDS_UPLOAD: "bg-amber-500/20 text-amber-300",
  NEEDS_CLOUD_UPDATE: "bg-sky-500/20 text-sky-300",
  CONFLICT: "bg-rose-500/20 text-rose-300",
  REMOTE_ONLY: "bg-purple-500/20 text-purple-300",
  LOCAL_OFFLOADED: "bg-slate-700 text-slate-300",
};

export const CloudReconciliationPanel: React.FC = () => {
  const queryClient = useQueryClient();
  const folders = useQuery(rootsQuery).data ?? [];
  const [remoteName, setRemoteName] = useState("gdrive");
  const [folderPath, setFolderPath] = useState("");
  const [filter, setFilter] = useState<SyncState>("ALL");
  const [syncing, setSyncing] = useState(false);
  const [busyIds, setBusyIds] = useState<ReadonlySet<string>>(new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The record whose upload was refused because its file has no current whole reading.
  const [toRead, setToRead] = useState<string | null>(null);
  const typedRemote = useRef(false);

  // gcTime 0: nothing kept from an earlier visit is shown as the current state.
  const statusQuery = useQuery({
    queryKey: [...STATUS, remoteName],
    queryFn: () => api.cloudStatus(remoteName),
    gcTime: 0,
    placeholderData: keepPreviousData, // counts only: the cards do not jump while a name is typed
  });
  const recordsQuery = useQuery({
    queryKey: [...RECORDS, remoteName, filter],
    queryFn: () => api.cloudRecords(remoteName, filter === "ALL" ? null : filter),
    gcTime: 0,
  });
  const status = statusQuery.data;
  const records = recordsQuery.data;

  // The first configured remote is the default, until a name is typed.
  useEffect(() => {
    const remotes = status?.rclone_remotes ?? [];
    if (!typedRemote.current && remotes.length > 0 && !remotes.includes(remoteName)) {
      setRemoteName(remotes[0]);
    }
  }, [status, remoteName]);

  const failure = recordsQuery.error ?? statusQuery.error;
  const mayBeOld = recordsQuery.isRefetchError || statusQuery.isRefetchError;
  // A record is acted on only as just loaded.
  const recordsStale = recordsQuery.isFetching || recordsQuery.isError;

  const lookAgain = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: STATUS }),
      queryClient.invalidateQueries({ queryKey: RECORDS }),
    ]);
  };

  const handleSyncAndReconcile = async () => {
    setSyncing(true);
    setError(null);
    setNotice(null);
    try {
      await api.indexCloud(remoteName, folderPath);
      const result = await api.reconcileCloud(remoteName, folderPath);
      setNotice(
        `Reconciled against "${remoteName}". Safe to offload: ${size(result.reclaimable_bytes)}.`
      );
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      await lookAgain(); // before a button can be used again
      setSyncing(false);
    }
  };

  const act = async (recordId: string, run: () => Promise<string>) => {
    setBusyIds((prev) => new Set(prev).add(recordId));
    setError(null);
    setNotice(null);
    setToRead(null);
    try {
      setNotice(await run());
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      await lookAgain();
      setBusyIds((prev) => new Set([...prev].filter((id) => id !== recordId)));
    }
  };

  const handleUpload = (recordId: string, destination: string) =>
    window.confirm(`Upload to this place in the cloud?\n\n${destination}`) &&
    void act(recordId, async () => {
      const data = await api.uploadCloud(recordId).catch((err: unknown) => {
        if (errorMessage(err).includes("has to be read again first")) setToRead(recordId);
        throw err;
      });
      return `Uploaded & checksum-verified on cloud: ${data.remote_path}`;
    });

  const handleReadNow = (recordId: string) =>
    act(recordId, async () => {
      const data = await api.readAgainForUpload(recordId);
      if (!data.read) throw new Error("The file could not be read just now. Try again later.");
      if (data.reason) throw new Error(`Read, but it still cannot be uploaded: ${data.reason}.`);
      return "Read in full. You can upload it now.";
    });

  const handleSafeOffload = (recordId: string) =>
    act(recordId, async () => {
      const data = await api.offloadCloud(recordId).finally(() => void filesMoved(queryClient));
      return `Verified cloud checksum & moved local copy to quarantine (${size(data.reclaimed_bytes)}).`;
    });

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-5 text-slate-100 shadow-lg">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
        <div>
          <h2 className="text-lg font-semibold text-white">
            Cloud Reconciliation &amp; Safe Offload
          </h2>
          <p className="text-xs text-slate-400">
            Checks which files on your drives are already in Google Drive before freeing space. Private folders are left out by default.
          </p>
          {folders.length > 0 && (
            <p className="mt-1 text-xs text-slate-500">
              New uploads go to a place of their own for each folder:{" "}
              {folders.map((f) => `Solid Engine/${f.id.replace(/-/g, "").slice(0, 8)} is ${f.name}`).join(", ")}.
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            value={remoteName}
            onChange={(e) => {
              typedRemote.current = true;
              setRemoteName(e.target.value);
            }}
            placeholder="Remote (e.g. gdrive)"
            className="w-36 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
          />
          <input
            value={folderPath}
            onChange={(e) => setFolderPath(e.target.value)}
            placeholder="Subfolder (optional)"
            className="w-40 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
          />
          <button
            onClick={handleSyncAndReconcile}
            disabled={syncing}
            className="rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {syncing ? "Reconciling..." : "Sync & Reconcile"}
          </button>
        </div>
      </div>

      {status?.moved && <MovedNote moved={status.moved} />}

      {status && (
        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div className="rounded-lg border border-emerald-800/50 bg-emerald-950/30 p-3">
            <div className="text-[11px] text-emerald-300">Synced &amp; Safe to Offload</div>
            <div className="mt-1 text-lg font-bold text-white">
              {status.counts.SYNCED_VERIFIED || 0}
            </div>
            <div className="text-[11px] text-slate-400">
              {size(status.reclaimable_bytes)} reclaimable
            </div>
          </div>
          <div className="rounded-lg border border-amber-800/50 bg-amber-950/30 p-3">
            <div className="text-[11px] text-amber-300">Needs Upload</div>
            <div className="mt-1 text-lg font-bold text-white">
              {status.counts.NEEDS_UPLOAD || 0}
            </div>
            <div className="text-[11px] text-slate-400">Local drive only</div>
          </div>
          <div className="rounded-lg border border-sky-800/50 bg-sky-950/30 p-3">
            <div className="text-[11px] text-sky-300">Needs Cloud Update</div>
            <div className="mt-1 text-lg font-bold text-white">
              {status.counts.NEEDS_CLOUD_UPDATE || 0}
            </div>
            <div className="text-[11px] text-slate-400">Local copy newer</div>
          </div>
          <div className="rounded-lg border border-purple-800/50 bg-purple-950/30 p-3">
            <div className="text-[11px] text-purple-300">Cloud Only</div>
            <div className="mt-1 text-lg font-bold text-white">
              {status.counts.REMOTE_ONLY || 0}
            </div>
            <div className="text-[11px] text-slate-400">Zero local disk used</div>
          </div>
        </div>
      )}

      {mayBeOld && (
        <div role="alert" className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          Could not refresh ({errorMessage(failure)}). What you see may be old.{" "}
          <button onClick={lookAgain} className="underline">
            Try again
          </button>
        </div>
      )}
      {!mayBeOld && failure && (
        <div role="alert" className="mt-3 rounded-lg border border-rose-700/60 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">
          Could not load the cloud records ({errorMessage(failure)}).{" "}
          <button onClick={lookAgain} className="underline">
            Try again
          </button>
        </div>
      )}
      {notice && (
        <div className="mt-3 rounded-lg border border-emerald-700/60 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-300">
          {notice}
        </div>
      )}
      {error && (
        <div className="mt-3 rounded-lg border border-rose-700/60 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">
          {error}
          {toRead && (
            <button
              type="button"
              disabled={busyIds.has(toRead)}
              onClick={() => handleReadNow(toRead)}
              className="ml-3 rounded-md border border-rose-600 px-2 py-1 font-medium hover:bg-rose-900/60 disabled:opacity-40"
            >
              Read this file now
            </button>
          )}
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-1.5 text-xs">
        {(
          [
            "ALL",
            "SYNCED_VERIFIED",
            "NEEDS_UPLOAD",
            "NEEDS_CLOUD_UPDATE",
            "CONFLICT",
            "REMOTE_ONLY",
          ] as SyncState[]
        ).map((tab) => (
          <button
            key={tab}
            onClick={() => setFilter(tab)}
            className={`rounded-md px-2.5 py-1 font-medium ${
              filter === tab
                ? "bg-indigo-600 text-white"
                : "bg-slate-800 text-slate-300 hover:bg-slate-700"
            }`}
          >
            {tab.replace(/_/g, " ")}
          </button>
        ))}
      </div>

      <div className="mt-3 space-y-2">
        {!records ? null : records.length === 0 ? (
          <p className="py-6 text-center text-xs text-slate-500">
            No comparison results for this filter yet. Click Sync &amp; Reconcile to compare your drives against the cloud.
          </p>
        ) : (
          records.map((rec) => (
            <div
              key={rec.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate font-medium text-slate-100"><PathText value={rec.filename} /></span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                      BADGE_STYLES[rec.state] || "bg-slate-800 text-slate-300"
                    }`}
                  >
                    {rec.state}
                  </span>
                </div>
                <div className="mt-0.5 truncate text-slate-400">
                  <PathText value={rec.local_path || rec.remote_path} /> •{" "}
                  {size(rec.local_size_bytes ?? rec.remote_size_bytes)}
                </div>
                {(rec.state === "NEEDS_UPLOAD" || rec.state === "NEEDS_CLOUD_UPDATE") && (
                  <div className="mt-0.5 truncate text-slate-500">
                    Goes to {rec.remote_name}:<PathText value={rec.remote_path} />
                  </div>
                )}
                {rec.state === "CONFLICT" && rec.reason && <div className="mt-0.5 text-amber-200">{rec.reason}</div>}
                {rec.carries_place !== false &&
                  (rec.state === "NEEDS_UPLOAD" || rec.state === "NEEDS_CLOUD_UPDATE") && (
                    <div className="mt-0.5 text-amber-200">
                      {rec.carries_place
                        ? "This photo says where it was taken. Uploading it sends that too."
                        : "This photo may say where it was taken. Uploading it would send that too."}
                    </div>
                  )}
              </div>
              <div className="flex gap-2">
                {(rec.state === "NEEDS_UPLOAD" || rec.state === "NEEDS_CLOUD_UPDATE") && (
                  <button
                    onClick={() => handleUpload(rec.id, `${rec.remote_name}:${rec.remote_path}`)}
                    disabled={syncing || recordsStale || busyIds.has(rec.id)}
                    className="rounded-md bg-sky-600 px-2.5 py-1 font-medium text-white hover:bg-sky-500 disabled:opacity-40"
                  >
                    {busyIds.has(rec.id) ? "Uploading..." : "Upload & Verify"}
                  </button>
                )}
                {rec.state === "SYNCED_VERIFIED" && rec.safe_to_offload && (
                  <button
                    onClick={() => handleSafeOffload(rec.id)}
                    disabled={syncing || recordsStale || busyIds.has(rec.id)}
                    className="rounded-md bg-emerald-700 px-2.5 py-1 font-medium text-white hover:bg-emerald-600 disabled:opacity-40"
                  >
                    {busyIds.has(rec.id) ? "Verifying..." : "Safe Offload"}
                  </button>
                )}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
};

export default CloudReconciliationPanel;
