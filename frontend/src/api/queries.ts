import type { components } from "./schema";
import { queryOptions, type QueryClient } from "@tanstack/react-query";

import { api } from "./client";

/**
 * The questions more than one part of the app asks, written once so they share one answer.
 * The first part of each key is a group of liveEvents.ts. gcTime 0: an answer kept from an
 * earlier visit is never shown as the current one.
 */
type Health = components["schemas"]["HealthResponse"];

export const healthQuery = queryOptions({ queryKey: ["system", "health"], queryFn: () => api.health() as Promise<Health>, gcTime: 0 });
export const incidentsQuery = queryOptions({
  queryKey: ["incidents", "open"],
  queryFn: () => api.listIncidents(true),
  gcTime: 0,
});
export const summaryQuery = queryOptions({ queryKey: ["dashboard", "summary"], queryFn: () => api.summary(), gcTime: 0 });
export const gpuStatusQuery = queryOptions({ queryKey: ["gpu", "status"], queryFn: () => api.gpuStatus(), gcTime: 0 });
export const usageTodayQuery = queryOptions({
  queryKey: ["gpu", "usage-today"],
  queryFn: () => api.usageToday(),
  gcTime: 0,
});
export const rootsQuery = queryOptions({ queryKey: ["system", "roots"], queryFn: () => api.listRoots(), gcTime: 0 });
export const projectsQuery = queryOptions({ queryKey: ["hub", "projects"], queryFn: () => api.listProjects(), gcTime: 0 });
/** How many files wait for an OK before they may go to the cloud. */
export const consentQuery = queryOptions({
  queryKey: ["consent", "waiting"],
  queryFn: async () => (await api.listProposals()).filter((p) => p.action_type === "CLOUD_SEND").length,
  gcTime: 0,
});

/** What an action on a folder, a file or a schedule can change outside the panel it was made in. */
const AFTER_ACTION = ["dashboard", "system", "workload", "incidents", "consent", "gpu", "hub"] as const;

/** Asks again and resolves when the answers are in, so buttons can stay off until then. */
export const askAgain = (client: QueryClient) =>
  Promise.all(AFTER_ACTION.map((group) => client.invalidateQueries({ queryKey: [group] })));
