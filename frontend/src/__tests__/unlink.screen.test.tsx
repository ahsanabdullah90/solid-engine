import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import HubPage from "../pages/HubPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const link = { target_type: "CATEGORY", target_id: "c1", name: "Health", private: true };
const file = (links: (typeof link)[]) => ({
  id: "a1",
  root_id: "r1",
  full_path: "/demo/scan.pdf",
  filename: "scan.pdf",
  ext: ".pdf",
  size_bytes: 10,
  sha256: null,
  summary: null,
  tags: [],
  status: links.length ? "LINKED" : "INBOX",
  missing_since: null,
  last_seen_at: "2026-01-01T00:00:00Z",
  links,
});

const screenWith = (links: (typeof link)[]) => {
  let now = links;
  const calls = mockFetchRoutes({
    "GET /api/projects": () => [],
    "GET /api/categories": () => [],
    "GET /api/assets": () => [file(now)],
    "DELETE /api/assets/a1/link/CATEGORY/c1": () => {
      now = [];
      return { asset_id: "a1", status: "INBOX" };
    },
  });
  renderWithClient(<HubPage />);
  return () => calls.filter((c) => c.method === "DELETE").length;
};
const remove = () => screen.findByRole("button", { name: "Remove from Health" });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("removing a wrong link", () => {
  it("asks first, says what a private link holds back, then removes it", async () => {
    const removed = screenWith([link]);
    const ask = vi.spyOn(window, "confirm").mockReturnValue(true);

    fireEvent.click(await remove());

    await screen.findByText("Removed from Health.");
    expect(removed()).toBe(1);
    expect(ask.mock.calls[0][0]).toContain('Remove "scan.pdf" from "Health"? The file stays where it is.');
    expect(ask.mock.calls[0][0]).toContain("After this its text may be sent to cloud AI, unless something else keeps it private.");
    expect(screen.queryByRole("button", { name: "Remove from Health" })).toBeNull();
  });

  it("says nothing about privacy for an ordinary link, and removes nothing on no", async () => {
    const removed = screenWith([{ ...link, private: false }]);
    const ask = vi.spyOn(window, "confirm").mockReturnValue(false);

    fireEvent.click(await remove());

    expect(ask.mock.calls[0][0]).not.toContain("private");
    expect(removed()).toBe(0);
  });
});
