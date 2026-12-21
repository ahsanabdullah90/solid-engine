import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import { mockFetchRoutes } from "./testUtils";

class CapturingWebSocket {
  static last: CapturingWebSocket | null = null;
  onopen: (() => void) | null = null;
  onmessage: ((msg: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    CapturingWebSocket.last = this;
  }
  close(): void {}
  send(): void {}
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const proposal = (action_type: string) => ({
  id: "11111111-1111-1111-1111-111111111111",
  asset_id: "22222222-2222-2222-2222-222222222222",
  action_type,
  payload: { filename: "IMG_2034.jpg" },
  reason: "too little readable text",
  status: "PROPOSED",
  created_at: "2026-12-21T09:00:00Z",
});

describe("Needs your OK badge", () => {
  it("shows the count of waiting cloud OKs and refreshes on a live event", async () => {
    vi.stubGlobal("WebSocket", CapturingWebSocket);
    let consentItems = [proposal("CLOUD_SEND")];
    mockFetchRoutes({
      "GET /api/proposals?status=PROPOSED": () => consentItems,
    });

    render(<App />);
    const badge = await screen.findByTestId("consent-badge");
    expect(badge.textContent).toContain("1");

    consentItems = [proposal("CLOUD_SEND"), proposal("CLOUD_SEND")];
    act(() => {
      CapturingWebSocket.last?.onmessage?.({
        data: JSON.stringify({
          id: "e1",
          type: "CLOUD_CONSENT_NEEDED",
          severity: "warning",
          title: "Some files need your OK before they go to Claude",
          timestamp: "2026-12-21T09:00:00Z",
        }),
      });
    });
    await waitFor(() => expect(screen.getByTestId("consent-badge").textContent).toContain("2"));
    expect(
      screen.getAllByText("Some files need your OK before they go to Claude").length
    ).toBeGreaterThan(0);
  });
});
