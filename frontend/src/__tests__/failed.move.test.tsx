import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import InboxAuditPage from "../pages/InboxAuditPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const failed = {
  id: "11111111-1111-1111-1111-111111111111",
  asset_id: "22222222-2222-2222-2222-222222222222",
  action_type: "MOVE",
  payload: { filename: "open.docx" },
  reason: "",
  status: "FAILED",
  created_at: "2026-12-26T09:00:00Z",
};

describe("A move that could not be carried out", () => {
  it("is listed with its reason and can be sorted again", async () => {
    const calls = mockFetchRoutes({
      "GET /api/proposals?status=PROPOSED": () => [],
      "GET /api/proposals?status=FAILED": () => [failed],
      "GET /api/proposals?status=OUT_OF_DATE": () => [],
      "GET /api/proposals?status=EXPIRED": () => [],
      "GET /api/audit?limit=50": () => [],
      "GET /api/rules": () => [],
      [`POST /api/proposals/${failed.id}/sort-again`]: () => ({ queued: true }),
    });

    renderWithClient(<InboxAuditPage />);

    await screen.findByText("Could not be moved");
    fireEvent.click(screen.getByText("Sort again"));
    await waitFor(() =>
      expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/sort-again"))).toBe(true)
    );
  });

  it("says why when the server wrote the reason down", async () => {
    const why = "A file named open.docx is already in that folder, so nothing was moved.";
    mockFetchRoutes({
      "GET /api/proposals?status=PROPOSED": () => [],
      "GET /api/proposals?status=FAILED": () => [
        { ...failed, payload: { ...failed.payload, failed_reason: why } },
      ],
      "GET /api/proposals?status=OUT_OF_DATE": () => [],
      "GET /api/proposals?status=EXPIRED": () => [],
      "GET /api/audit?limit=50": () => [],
      "GET /api/rules": () => [],
    });

    renderWithClient(<InboxAuditPage />);

    await screen.findByText(why);
  });
});
