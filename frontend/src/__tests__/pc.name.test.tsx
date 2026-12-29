import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import NotRunning from "../components/NotRunning";
import { mockFetchRoutes } from "./testUtils";

const health = { status: "ok", database: "ok", pgvector: "ok", redis: "ok", computer: "HOME-PC" };

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.title = "";
});

describe("which computer you are on", () => {
  it("is named under the app's name and in the window's title", async () => {
    mockFetchRoutes({ "GET /api/health": () => health });
    render(<App />);

    expect(await screen.findByTitle("This computer")).toHaveProperty("textContent", "HOME-PC");
    expect(document.title).toBe("HOME-PC · Solid Engine");
    expect(screen.queryByText(/is not running/)).toBeNull();
  });

  it("covers the page when the app stops answering, and uncovers it when it is back", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockFetchRoutes({ "GET /api/health": () => health });
    render(<App />);
    await screen.findByTitle("This computer");

    const answering = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    await vi.advanceTimersByTimeAsync(60_000);
    expect(await screen.findByText("Solid Engine is not running on HOME-PC")).toBeTruthy();

    vi.stubGlobal("fetch", answering);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(screen.queryByText(/is not running/)).toBeNull();
  });

  it("does not cover the page for an error the app itself sent", async () => {
    mockFetchRoutes({ "GET /api/health": () => ({ status: 500, body: { detail: "broken" } }) });
    render(<App />);

    expect(await screen.findByText("OFFLINE")).toBeTruthy();
    expect(screen.queryByText(/is not running/)).toBeNull();
  });

  it("says what to do", () => {
    render(<NotRunning computer="Laptop" />);
    expect(screen.getByRole("alert").textContent).toContain("Start it with the Solid Engine shortcut.");
  });
});
