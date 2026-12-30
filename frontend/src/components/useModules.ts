import { createContext, useContext, useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { ApiError, AppTab, AuditLogEntry } from "../api/client";
import type { components } from "../api/schema";

/** The features that can be switched on and off (GET/PUT /api/modules). */
export type ModuleState = components["schemas"]["ModuleRead"];
export type ModuleList = components["schemas"]["ModuleList"];

export type AppView = AppTab | "features";

export const MODULES_KEY = ["modules"] as const;

async function answer<T>(res: Response): Promise<T> {
  if (!res.ok) throw new ApiError(res.status, await res.text(), `Request failed (${res.status})`);
  return res.json() as Promise<T>;
}

export const fetchModules = async () => answer<ModuleList>(await fetch("/api/modules"));

export const switchModule = async (key: string, on: boolean, withOthers: boolean) =>
  answer<ModuleList>(
    await fetch(`/api/modules/${key}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ on, with_others: withOthers }),
    })
  );

export interface Modules {
  /** False only when the list says so: a screen is never hidden on a guess. */
  isOn: (key: string) => boolean;
  /** The answer is in (or cannot be had). Panels wait for this, so they never call a switched-off route. */
  ready: boolean;
  list: ModuleList | undefined;
  /** The stored list is broken: what is off here is paused, not switched off by the owner. */
  paused: boolean;
  /** Goes to the switches, where the control center offers it. */
  openFeatures?: () => void;
}

/** Without a provider everything is on, so a screen rendered by itself behaves as before. */
export const ModulesContext = createContext<Modules>({
  isOn: () => true,
  ready: true,
  list: undefined,
  paused: false,
});

export const useModules = () => useContext(ModulesContext);

/** Asks for the list once; the control center provides it to every screen. */
export function useModulesQuery(): Modules {
  const { data, isPending } = useQuery({ queryKey: MODULES_KEY, queryFn: fetchModules });
  return useMemo(() => {
    const off = new Set((data?.modules ?? []).filter((m) => !m.on).map((m) => m.key));
    return {
      isOn: (key: string) => !off.has(key),
      ready: !isPending,
      list: data,
      paused: data?.readable === false,
    };
  }, [data, isPending]);
}

/** What a recorded action did, in plain words. */
const ACTIONS: Record<string, string> = {
  MOVE: "Moved a file",
  RENAME: "Renamed a file",
  QUARANTINE: "Put a file in quarantine",
  ROLLBACK: "Undid a move",
  LINK: "Filed a file",
  LINK_REMOVED: "Removed a link from a file",
  FILE_DROP: "Added a dropped file",
  EXTERNAL_MOVE_DETECTED: "Saw a file moved outside the app",
  PERMANENT_PURGE: "Deleted a quarantined file for good",
  PURGE_STARTED: "Began deleting a quarantined file for good",
  PURGE_FAILED: "Could not delete a quarantined file",
  PURGE_MISSING: "Dropped a quarantined file that was already gone",
  CLOUD_UPLOAD_VERIFIED: "Uploaded a file to your cloud drive and checked it",
  CLOUD_SAFE_OFFLOAD: "Freed space: the file stays in your cloud drive",
  BACKUP_SNAPSHOT: "Made a backup",
  RESTIC_SETUP: "Set up backups",
  RESTORE_TEST: "Tested a restore",
  SETTINGS_UPDATE: "Changed settings",
  ROOT_RELOCATED: "Pointed a watched folder to its new place",
  VOLUME_VERIFY: "Checked a drive",
  VAULT_SEAL: "Locked a file in the Vault",
  VAULT_SEAL_COPY: "Put a locked copy in the Vault",
  VAULT_UNSEAL: "Unlocked a file from the Vault",
  VAULT_REPLACE: "Replaced a file from the Vault",
};

/** The audit log's switch entries in plain words; other entries keep their own name. */
export function auditTitle(entry: AuditLogEntry): string {
  const details = entry.details ?? {};
  switch (entry.action_type) {
    case "MODULE_SWITCHED_ON":
      return `Switched on: ${String(details.name)}`;
    case "MODULE_SWITCHED_OFF":
      return `Switched off: ${String(details.name)}`;
    case "MODULE_LIST_REPAIRED": {
      const off = Array.isArray(details.off) ? details.off.join(", ") : "";
      return `The on/off list could not be read and was written again. Off now: ${off || "nothing"}`;
    }
    default: {
      const started = entry.action_type.endsWith("_PENDING");
      const words = ACTIONS[started ? entry.action_type.slice(0, -"_PENDING".length) : entry.action_type];
      if (!words) return entry.action_type;
      return started ? `${words} (not finished)` : words;
    }
  }
}
