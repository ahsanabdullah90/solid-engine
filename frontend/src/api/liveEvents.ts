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
  "quarantine",
  "rules",
  "system",
  "vault",
  "workload",
] as const;
export type QueryGroup = (typeof queryGroups)[number];

export const FILES_CHANGED: QueryGroup[] = ["dashboard", "duplicates", "hub", "inbox", "quarantine"];

/** After an action of this window that moves files: no live event says so, and another screen
 * may be open, or may have loaded while the action ran. */
export const filesMoved = (client: QueryClient, except: QueryGroup[] = []) =>
  Promise.allSettled(
    FILES_CHANGED.filter((group) => !except.includes(group)).map((group) => client.invalidateQueries({ queryKey: [group] })),
  );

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
/** A scan sends file events all the time: the screens they feed are asked less often. */
export const FILE_BATCH_MS = 5000;
export const SOCKET_DOWN_REFRESH_MS = 30_000;

/**
 * Keeps query data fresh from the live events. Events are batched, because a scan sends many.
 * While the socket is down everything is asked again on a slow timer, so a screen is never
 * silently old, and once more when the socket is back.
 */
export function createLiveRefresh(client: QueryClient) {
  /** Groups gathered for `wait` milliseconds, then asked again together. */
  const gather = (wait: number) => {
    const stale = new Set<QueryGroup>();
    let timer: number | null = null;
    const flush = () => {
      timer = null;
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
      timer ??= window.setTimeout(flush, wait);
    };
    return {
      add(groups: readonly QueryGroup[]) {
        for (const group of groups) stale.add(group);
        schedule();
      },
      clear() {
        if (timer !== null) window.clearTimeout(timer);
        timer = null;
        stale.clear();
      },
    };
  };
  const soon = gather(BATCH_MS);
  const files = gather(FILE_BATCH_MS);
  let fallback: number | null = null;
  const refreshAll = () => soon.add(queryGroups);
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
      (groups === FILES_CHANGED ? files : soon).add(groups);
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
      soon.clear();
      files.clear();
    },
  };
}

export function useLiveRefresh(client: QueryClient) {
  const refresh = useMemo(() => createLiveRefresh(client), [client]);
  useEffect(() => refresh.stop, [refresh]);
  return refresh;
}
