import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import HubPage from "../pages/HubPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const workload = (waiting_to_read: number, run_now_until: string | null = null) => ({
  state: "waiting",
  reason: "Waiting: you are using the PC.",
  waiting_to_read,
  paused: false,
  run_now_until,
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Search while files wait to be read", () => {
  it("says how many are not read yet and can start reading now", async () => {
    let started = false;
    mockFetchRoutes({
      "GET /api/modules": () => ({ modules: [] }),
      "GET /api/projects": () => [],
      "GET /api/categories": () => [],
      "GET /api/assets": () => [],
      "GET /api/search": () => [],
      "POST /api/search": () => [],
      "GET /api/workload": () => workload(12),
      "POST /api/workload/run-now": () => {
        started = true;
        return workload(12, "2030-01-01T00:00:00Z");
      },
    });
    renderWithClient(<HubPage />);

    fireEvent.change(await screen.findByPlaceholderText(/Search across/), { target: { value: "garden" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    await screen.findByText("12 files are not read yet.");
    fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() => expect(started).toBe(true));
    await screen.findByText("Reading now.");
  });
});
