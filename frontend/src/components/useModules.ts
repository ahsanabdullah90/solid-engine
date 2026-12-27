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
    default:
      return entry.action_type;
  }
}
