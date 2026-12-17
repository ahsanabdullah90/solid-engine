import { describe, expect, it, vi } from "vitest";

import { REQUEST_GUARD_HEADER, withRequestGuard } from "../api/requestGuard";

describe("withRequestGuard", () => {
  it("adds the guard header to change requests only", async () => {
    const seen: Array<{ method?: string; headers: Headers }> = [];
    const base = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      seen.push({ method: init?.method, headers: new Headers(init?.headers) });
      return new Response("{}");
    }) as unknown as typeof fetch;

    const guarded = withRequestGuard(base);
    await guarded("/api/roots", { method: "POST", body: "{}" });
    await guarded("/api/roots");
    await guarded("/api/roots", { method: "patch" });

    expect(seen[0].headers.get(REQUEST_GUARD_HEADER)).toBe("1");
    expect(seen[1].headers.get(REQUEST_GUARD_HEADER)).toBeNull();
    expect(seen[2].headers.get(REQUEST_GUARD_HEADER)).toBe("1");
  });

  it("keeps headers the caller already set", async () => {
    let received = new Headers();
    const base = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      received = new Headers(init?.headers);
      return new Response("{}");
    }) as unknown as typeof fetch;

    await withRequestGuard(base)("/api/x", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    });
    expect(received.get("Content-Type")).toBe("application/json");
    expect(received.get(REQUEST_GUARD_HEADER)).toBe("1");
  });
});
