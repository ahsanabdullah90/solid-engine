import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";

afterEach(() => vi.unstubAllGlobals());

describe("a call with a header of its own", () => {
  it("still says that its body is JSON, or the server refuses it", async () => {
    const sent: Headers[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        sent.push(new Headers(init?.headers));
        return new Response("{}", { status: 200 });
      })
    );
    await api.updateApiKeys({ anthropic: "sk-ant-demo" });
    expect(sent[0].get("Content-Type")).toBe("application/json");
    expect(sent[0].get("X-Solid-Confirm")).toBe("save");
  });
});
