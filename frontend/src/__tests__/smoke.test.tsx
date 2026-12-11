import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import ErrorBoundary from "../components/ErrorBoundary";

class OfflineWebSocket {
  onopen: (() => void) | null = null;
  onmessage: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  close(): void {}
  send(): void {}
}

beforeEach(() => {
  // Backend offline: every request fails, the UI must still render.
  vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("backend offline"))));
  vi.stubGlobal("WebSocket", OfflineWebSocket);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Control Center smoke tests", () => {
  it("renders the app shell while the backend is offline", async () => {
    render(<App />);
    expect((await screen.findAllByText("Command Center")).length).toBeGreaterThan(0);
  });

  it("shows the crash fallback when a child component throws", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const Boom = (): JSX.Element => {
      throw new Error("render failure");
    };
    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>
    );
    expect(screen.getByText("Control Center UI Encountered an Error")).toBeTruthy();
  });
});
