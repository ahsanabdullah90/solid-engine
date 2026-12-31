import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "../api/client";
import PathText from "./PathText";

/** Warns when the database sits inside the app folder or a cloud-synced folder. Moving it is done by hand, after the owner's OK. */
export default function DatabasePlaceCard() {
  const place = useQuery({ queryKey: ["system", "database-place"], queryFn: () => api.databasePlace(), gcTime: 0 }).data;
  const client = useQueryClient();
  const close = useMutation({
    mutationFn: () => api.keepDatabasePrivate(),
    onSuccess: () => client.invalidateQueries({ queryKey: ["system", "database-place"] }),
  });

  if (!place) {
    return null;
  }
  const open = place.open_to_others.length > 0;
  const misplaced = place.inside_app_folder || place.cloud_synced_by.length > 0 || Boolean(place.own_folder);
  if (!open && !misplaced) {
    return null;
  }
  const synced = place.cloud_synced_by.length > 0;
  const title = place.inside_app_folder
    ? "Move your database out of the app folder"
    : synced
      ? "Your database is in a synced folder"
      : `Your database is in your ${place.own_folder} folder`;

  return (
    <div className="surface-card rounded-2xl border border-amber-400/30 p-4">
      {misplaced && (
        <>
          <h2 className="font-display text-sm font-bold text-white">
            {title}
          </h2>
          <p className="mt-1 text-xs text-slate-300">
            {place.inside_app_folder && "Your database is inside the app folder. Deleting or re-downloading the app can remove it."}
            {!place.inside_app_folder && synced && "Your database is inside a folder that syncs to the cloud."}
            {synced && ` It syncs to ${place.cloud_synced_by.join(", ")}.`}
            {place.own_folder &&
              ` It is inside your ${place.own_folder} folder. A folder there is easily moved, renamed or tidied away, and then the app cannot start.`}
          </p>
          {place.move_command ? (
            <p className="mt-2 text-xs text-slate-400">
              Choose an empty folder on another drive, then ask for the move. Nothing moves until you approve it.
              Close Solid Engine before the command runs.
              Command (from the repo folder): <code className="text-slate-200">{place.move_command}</code>
            </p>
          ) : (
            <p className="mt-2 text-xs text-slate-400">
              {synced
                ? "Turn off cloud syncing for this folder in your cloud app: "
                : "There is no button to move it yet. Do not move or rename this folder: "}
              <PathText value={place.data_folder} />
            </p>
          )}
        </>
      )}
      {open && (
        <div className={misplaced ? "mt-4" : ""}>
          <h2 className="font-display text-sm font-bold text-white">
            Other accounts on this computer can get into your database
          </h2>
          <p className="mt-1 text-xs text-slate-300">
            Anyone who signs in to this computer could read or change it. This keeps these folders to your account,
            Windows itself and administrators:
          </p>
          <ul className="mt-1 text-xs text-slate-400">
            {place.open_to_others.map((folder) => (
              <li key={folder}>
                <PathText value={folder} />
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="mt-2 rounded-lg border border-amber-400/40 px-3 py-1 text-xs text-white"
            disabled={close.isPending}
            onClick={() => close.mutate()}
          >
            Keep them private
          </button>
          {(close.isError || (close.data?.still_open.length ?? 0) > 0) && (
            <p role="alert" className="mt-2 text-xs text-amber-300">
              That did not work for every folder. An administrator may need to change them in the folder's properties.
            </p>
          )}
        </div>
      )}
    </div>
  );
}
