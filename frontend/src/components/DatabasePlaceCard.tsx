import { useQuery } from "@tanstack/react-query";

import { api } from "../api/client";
import PathText from "./PathText";

/** Warns when the database sits inside the app folder or a cloud-synced folder. Moving it is done by hand, after the owner's OK. */
export default function DatabasePlaceCard() {
  const place = useQuery({ queryKey: ["system", "database-place"], queryFn: () => api.databasePlace(), gcTime: 0 }).data;

  if (!place || (!place.inside_app_folder && place.cloud_synced_by.length === 0 && !place.own_folder)) {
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
    </div>
  );
}
