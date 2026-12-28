import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import InboxAuditPage from "../pages/InboxAuditPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const consent = {
  id: "11111111-1111-1111-1111-111111111111",
  asset_id: "22222222-2222-2222-2222-222222222222",
  action_type: "CLOUD_SEND",
  payload: { filename: "IMG_2034.jpg" },
  reason: "This image has too little readable text to check for private content.",
  status: "PROPOSED",
  created_at: "2026-12-17T09:00:00Z",
};

describe("Needs your OK (cloud consent)", () => {
  it("shows the item with its three choices and sends the chosen one", async () => {
    const calls = mockFetchRoutes({
      "GET /api/proposals?status=PROPOSED": () => [consent],
      "GET /api/audit?limit=50": () => [],
      "GET /api/rules": () => [],
      [`POST /api/proposals/${consent.id}/decide`]: () => ({ result: "REJECTED" }),
    });

    renderWithClient(<InboxAuditPage />);

    await screen.findByText("Needs your OK: send to Claude? (1)");
    expect(screen.getByText("IMG_2034.jpg")).toBeTruthy();
    expect(screen.getByText("Send")).toBeTruthy();
    expect(screen.getByText("Keep on this computer")).toBeTruthy();
    expect(screen.getByText("Always keep this folder on this computer")).toBeTruthy();

    fireEvent.click(screen.getByText("Keep on this computer"));

    await waitFor(() => {
      const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/decide"));
      expect(post?.body).toEqual({ approved: false });
    });
  });

  it("says that the picture itself is sent, not only its name", async () => {
    mockFetchRoutes({
      "GET /api/proposals?status=PROPOSED": () => [consent],
      "GET /api/audit?limit=50": () => [],
      "GET /api/rules": () => [],
    });
    renderWithClient(<InboxAuditPage />);
    await screen.findByText(/the picture and its file name go to Claude\. Its folder path does not\./);
    expect(document.body.textContent).not.toMatch(/only its file name/);
  });
});
