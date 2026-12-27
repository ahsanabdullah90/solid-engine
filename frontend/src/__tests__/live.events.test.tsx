import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, switchedOffModule } from "../api/client";
import { BATCH_MS, createLiveRefresh, FILE_BATCH_MS, SOCKET_DOWN_REFRESH_MS } from "../api/liveEvents";
import { createQueryClient } from "../api/queryClient";
import { mockFetchRoutes } from "./testUtils";

/** A screen showing this group: every request for its data is counted. */
function watch(client: QueryClient, group: string, answer: () => Promise<number> = async () => 1) {
  const request = vi.fn(answer);
  const stop = new QueryObserver(client, { queryKey: [group], queryFn: request }).subscribe(() => undefined);
  return { request, stop };
}

describe("live events", () => {
  let client: QueryClient;

  beforeEach(() => {
    vi.useFakeTimers();
    client = createQueryClient();
  });
  afterEach(() => {
    client.clear();
    vi.useRealTimers();
  });

  it("asks again once for a burst of events, and only for what they make stale", async () => {
    const drives = watch(client, "drives");
    const rules = watch(client, "rules");
    await vi.advanceTimersByTimeAsync(0);
    const live = createLiveRefresh(client);

    for (let i = 0; i < 20; i += 1) live.onEvent("VOLUME_MOUNTED");
    await vi.advanceTimersByTimeAsync(BATCH_MS);

    expect(drives.request).toHaveBeenCalledTimes(2);
    expect(rules.request).toHaveBeenCalledTimes(1);
  });

  it("asks less often for file events than for the others", async () => {
    const duplicates = watch(client, "duplicates");
    const drives = watch(client, "drives");
    await vi.advanceTimersByTimeAsync(0);
    const live = createLiveRefresh(client);

    live.onEvent("FILE_INDEXED");
    live.onEvent("VOLUME_MOUNTED");
    await vi.advanceTimersByTimeAsync(BATCH_MS);
    expect(drives.request).toHaveBeenCalledTimes(2);
    expect(duplicates.request).toHaveBeenCalledTimes(1);

    live.onEvent("FILE_INDEXED"); // a scan goes on: the wait does not start again
    await vi.advanceTimersByTimeAsync(FILE_BATCH_MS - BATCH_MS);
    expect(duplicates.request).toHaveBeenCalledTimes(2);

    live.onEvent("DUPLICATE_FOUND");
    await vi.advanceTimersByTimeAsync(BATCH_MS);
    expect(duplicates.request).toHaveBeenCalledTimes(3);
  });

  it("asks after a request that was already under way, without cancelling it", async () => {
    let answerFirst: () => void = () => undefined;
    let asked = 0;
    const drives = watch(client, "drives", () => {
      asked += 1;
      return asked > 1 ? Promise.resolve(2) : new Promise((resolve) => (answerFirst = () => resolve(1)));
    });
    const live = createLiveRefresh(client);

    live.onEvent("VOLUME_MOUNTED");
    await vi.advanceTimersByTimeAsync(BATCH_MS * 3);
    expect(drives.request).toHaveBeenCalledTimes(1); // still waiting for the first answer

    answerFirst();
    await vi.advanceTimersByTimeAsync(BATCH_MS);
    expect(drives.request).toHaveBeenCalledTimes(2);
    expect(client.getQueryData(["drives"])).toBe(2);
  });

  it("asks everything again for an event it does not know", async () => {
    const rules = watch(client, "rules");
    await vi.advanceTimersByTimeAsync(0);
    const live = createLiveRefresh(client);

    live.onEvent("SOMETHING_NEW");
    await vi.advanceTimersByTimeAsync(BATCH_MS);

    expect(rules.request).toHaveBeenCalledTimes(2);
  });

  it("asks on a slow timer while the socket is down, and once more when it is back", async () => {
    const backups = watch(client, "backups");
    await vi.advanceTimersByTimeAsync(0);
    const live = createLiveRefresh(client);

    live.onConnection(true); // the first connection asks nothing
    await vi.advanceTimersByTimeAsync(SOCKET_DOWN_REFRESH_MS * 2);
    expect(backups.request).toHaveBeenCalledTimes(1);

    live.onConnection(false);
    live.onConnection(false); // every failed retry reports it again
    await vi.advanceTimersByTimeAsync(SOCKET_DOWN_REFRESH_MS + BATCH_MS);
    expect(backups.request).toHaveBeenCalledTimes(2);

    live.onConnection(true);
    await vi.advanceTimersByTimeAsync(BATCH_MS);
    expect(backups.request).toHaveBeenCalledTimes(3);
    await vi.advanceTimersByTimeAsync(SOCKET_DOWN_REFRESH_MS * 2);
    expect(backups.request).toHaveBeenCalledTimes(3);
  });
});

describe("refused requests", () => {
  afterEach(() => vi.unstubAllGlobals());

  const refusal = async (status: number, body: unknown) => {
    mockFetchRoutes({ "GET /api/health": () => ({ status, body }) });
    return api.health().then(
      () => null,
      (error: unknown) => error
    );
  };

  it("keeps the answer's text as the message, with its status", async () => {
    const error = await refusal(409, { detail: "Already decided." });
    expect(error).toBeInstanceOf(ApiError);
    expect(String(error)).toBe('Error: {"detail":"Already decided."}');
    expect((error as ApiError).status).toBe(409);
    expect(switchedOffModule(error)).toBeNull();
  });

  it("reads a switched-off module only from a 409 that names one", async () => {
    expect(switchedOffModule(await refusal(409, { detail: "This feature is switched off.", module: "vault" }))).toBe("vault");
    expect(switchedOffModule(await refusal(404, { module: "vault" }))).toBeNull();
    expect(switchedOffModule(new Error("offline"))).toBeNull();
  });
});
