import { useEffect, useMemo, useRef } from "react";
import type { QueryClient } from "@tanstack/react-query";

/** The first part of every query key: one group per kind of data. */
export const queryGroups = [
  "backups",
  "consent",
  "dashboard",
  "drives",
  "duplicates",
  "expiry",
  "gpu",
  "hub",
  "inbox",
  "incidents",
  "modules",
  "proposals",
  "rules",
  "system",
  "workload",
] as const;
export type QueryGroup = (typeof queryGroups)[number];

const FILES_CHANGED: QueryGroup[] = ["dashboard", "duplicates", "hub", "inbox"];

/** What each live event makes stale. An event only says "ask again": its content is not used. */
export const EVENT_GROUPS: Record<string, QueryGroup[]> = {
  BACKUP_SNAPSHOT: ["backups"],
  CLOUD_CONSENT_NEEDED: ["consent", "proposals"],
  DUPLICATE_FOUND: ["dashboard", "duplicates"],
  EXPIRY_REMINDER: ["expiry"],
  FILE_DROPPED: FILES_CHANGED,
  FILE_INDEXED: FILES_CHANGED,
  FILE_TRANSCRIBED: FILES_CHANGED,
  FILES_READ: FILES_CHANGED,
  GPU_QUEUE: ["gpu", "workload"],
  PROPOSAL_CREATED: ["dashboard", "inbox", "proposals"],
  RULE_SUGGESTED: ["rules"],
  SEARCH_INDEX_UPDATED: FILES_CHANGED,
  SYSTEM_INCIDENT: ["incidents"],
  VOLUME_EJECTED: ["drives"],
  VOLUME_MOUNTED: ["drives"],
  VOLUME_VERIFIED: ["drives"],
  WATCHER: FILES_CHANGED,
};

export const BATCH_MS = 1000;
export const SOCKET_DOWN_REFRESH_MS = 30_000;

/**
 * Keeps query data fresh from the live events. Events are batched, because a scan sends many.
 * While the socket is down everything is asked again on a slow timer, so a screen is never
 * silently old, and once more when the socket is back.
 */
export function createLiveRefresh(client: QueryClient) {
  const stale = new Set<QueryGroup>();
  let batch: number | null = null;
  let fallback: number | null = null;

  const flush = () => {
    batch = null;
    for (const group of stale) {
      // A request already under way may have been answered before the event, and cancelling
      // it on every event could keep a slow one from ever finishing: ask after it instead.
      if (client.isFetching({ queryKey: [group] }) > 0) continue;
      stale.delete(group);
      void client.invalidateQueries({ queryKey: [group] });
    }
    if (stale.size > 0) schedule();
  };
  const schedule = () => {
    batch ??= window.setTimeout(flush, BATCH_MS);
  };
  const refreshAll = () => {
    for (const group of queryGroups) stale.add(group);
    schedule();
  };
  const stopFallback = () => {
    if (fallback !== null) window.clearInterval(fallback);
    fallback = null;
  };

  return {
    onEvent(type: string) {
      const groups = EVENT_GROUPS[type];
      if (!groups) {
        refreshAll(); // an event this map does not know yet
        return;
      }
      for (const group of groups) stale.add(group);
      schedule();
    },
    onConnection(up: boolean) {
      if (!up) {
        fallback ??= window.setInterval(refreshAll, SOCKET_DOWN_REFRESH_MS);
      } else if (fallback !== null) {
        stopFallback();
        refreshAll(); // events were missed while it was down
      }
    },
    stop() {
      stopFallback();
      if (batch !== null) window.clearTimeout(batch);
      batch = null;
      stale.clear();
    },
  };
}

export function useLiveRefresh(client: QueryClient) {
  const refresh = useMemo(() => createLiveRefresh(client), [client]);
  useEffect(() => refresh.stop, [refresh]);
  return refresh;
}
