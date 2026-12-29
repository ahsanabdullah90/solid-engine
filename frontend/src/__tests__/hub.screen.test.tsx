import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createLiveRefresh } from "../api/liveEvents";
import { createQueryClient } from "../api/queryClient";
import ProjectTimelinePanel from "../components/ProjectTimelinePanel";
import HubPage from "../pages/HubPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const asset = (id: string, filename: string) => ({
  id,
  root_id: "r1",
  full_path: `/demo/${filename}`,
  filename,
  ext: ".txt",
  size_bytes: 10,
  sha256: null,
  summary: null,
  tags: [],
  status: "INBOX",
  links: [],
  missing_since: null,
  last_seen_at: "2026-01-01T00:00:00Z",
});

const BASE = {
  "GET /api/modules": () => ({ modules: [] }),
  "GET /api/projects": () => [{ id: "p1", name: "Alpha" }],
  "GET /api/categories": () => [],
};

const names = () => screen.getAllByText(/\.txt$/, { selector: "td div.font-medium" }).map((e) => e.textContent);
const indexButtons = () => screen.getAllByRole<HTMLButtonElement>("button", { name: /Index|Processing/ });

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("Projects & Hub", () => {
  it("keeps the rows in place when a scan changes the order, and adds new ones at the end", async () => {
    let list = [asset("a", "one.txt"), asset("b", "two.txt")];
    mockFetchRoutes({ ...BASE, "GET /api/assets": () => list });
    const client = createQueryClient();
    renderWithClient(<HubPage />, client);
    await screen.findByText("two.txt");
    list = [asset("c", "new.txt"), asset("b", "two.txt"), asset("a", "one.txt")];
    await client.invalidateQueries({ queryKey: ["hub"] });
    await screen.findByText("new.txt");
    expect(names()).toEqual(["one.txt", "two.txt", "new.txt"]);
  });

  it("locks a row until the list is loaded again, and all rows when that fails", async () => {
    let loads = 0;
    let answer = () => {};
    mockFetchRoutes({
      ...BASE,
      "GET /api/assets": async () => {
        loads += 1;
        if (loads === 1) return [asset("a", "one.txt"), asset("b", "two.txt")];
        await new Promise<void>((done) => (answer = done));
        return { status: 500, body: { detail: "no database" } };
      },
      "POST /api/assets/a/index": () => ({ status: "indexed" }),
      "POST /api/assets/a/classify": () => ({}),
    });
    renderWithClient(<HubPage />);
    await screen.findByText("one.txt");
    fireEvent.click(indexButtons()[0]);
    await waitFor(() => expect(loads).toBe(2));
    expect(indexButtons().map((b) => b.disabled)).toEqual([true, false]);
    answer();
    await screen.findByText(/Could not refresh \(no database\)/);
    await waitFor(() => expect(indexButtons().map((b) => b.disabled)).toEqual([true, true]));
  });

  it.each([
    [{ status: "deferred", reason: "module_state_unreadable" }, undefined, /Not indexed yet: the app could not read/, false],
    [{ status: "skipped", reason: "asset_missing" }, undefined, "Not indexed: the file is no longer there.", false],
    [{ status: "indexed" }, "AWAITING_APPROVAL", /A suggestion waits for your OK/, true],
    [{ status: "indexed" }, "INBOX", /No sure match/, true],
    [{ status: "indexed" }, "LINKED", "Asset indexed and classified.", true],
  ])("says how indexing %o and sorting (%s) ended", async (indexed, sorted, words, sorts) => {
    const calls = mockFetchRoutes({
      ...BASE,
      "GET /api/assets": () => [asset("a", "one.txt")],
      "POST /api/assets/a/index": () => indexed,
      "POST /api/assets/a/classify": () => ({ final_status: sorted }),
    });
    renderWithClient(<HubPage />);
    await screen.findByText("one.txt");
    fireEvent.click(indexButtons()[0]);
    await screen.findByText(words);
    expect(calls.some((c) => c.url.endsWith("/classify"))).toBe(sorts);
  });

  it("says when sorting failed after the file was indexed", async () => {
    mockFetchRoutes({
      ...BASE,
      "GET /api/assets": () => [asset("a", "one.txt")],
      "POST /api/assets/a/index": () => ({ status: "indexed" }),
      "POST /api/assets/a/classify": () => ({ status: 500, body: { detail: "no answer" } }),
    });
    renderWithClient(<HubPage />);
    await screen.findByText("one.txt");
    fireEvent.click(indexButtons()[0]);
    await screen.findByText("Asset indexed, but sorting failed: no answer");
  });

  it("asks the cloud for a recap only when the button is pressed", async () => {
    const calls = mockFetchRoutes({
      ...BASE,
      "GET /api/projects/p1/timeline": () => ({ events: [] }),
      "GET /api/digest/weekly": (call) => ({
        markdown: "# Digest",
        ai_recap: call.url.includes("use_ai_summary=true") ? "Three things." : null,
      }),
    });
    const client = createQueryClient();
    renderWithClient(<ProjectTimelinePanel />, client);
    fireEvent.click(screen.getByRole("button", { name: "Weekly Digest" }));
    await screen.findByText("# Digest");
    fireEvent.click(screen.getByRole("button", { name: /Recap/ }));
    await screen.findByText(/Three things\./);
    const cloud = () => calls.filter((c) => c.url.includes("use_ai_summary=true")).length;
    const plain = () => calls.filter((c) => c.url.includes("use_ai_summary=false")).length;
    const before = plain();
    vi.useFakeTimers();
    const live = createLiveRefresh(client);
    live.onEvent("FILE_INDEXED");
    live.onConnection(false);
    await vi.advanceTimersByTimeAsync(60_000);
    live.onConnection(true);
    live.stop();
    vi.useRealTimers();
    await waitFor(() => expect(plain()).toBeGreaterThan(before));
    expect(cloud()).toBe(1);
    expect(screen.getByText(/Three things\./)).toBeTruthy();
  });
});
