import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import DashboardPage from "../pages/DashboardPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const answered = {
  "GET /api/dashboard/summary": () => ({}),
  "GET /api/gpu/status": () => ({ loaded_models: [], vram_total_mb: 0, vram_used_mb: 0 }),
  "GET /api/usage/today": () => ({ today_spend_usd: 0, daily_cap_usd: 1, remaining_usd: 1 }),
  "GET /api/roots": () => [],
  "POST /api/folders/pick": () => ({ path: "E:\\Scans" }),
  "POST /api/roots": () => ({ id: "r1" }),
  "POST /api/roots/r1/reconcile": () => ({ root_id: "r1" }),
};

describe("adding an intake folder", () => {
  it("is private, cannot be made otherwise, and is sent as an intake folder", async () => {
    const calls = mockFetchRoutes(answered);
    renderWithClient(<DashboardPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Choose a folder…" }));
    await screen.findByDisplayValue("Scans");

    const privately = screen.getByRole<HTMLInputElement>("checkbox", { name: /never sent to cloud AI/ });
    fireEvent.click(privately); // off, then the folder is made an intake folder
    fireEvent.click(screen.getByRole("checkbox", { name: /intake folder/ }));
    expect([privately.checked, privately.disabled]).toEqual([true, true]);
    fireEvent.click(screen.getByRole("button", { name: "Add Watched Folder" }));

    expect(await screen.findByText(/^Folder added\./)).toBeTruthy();
    const sent = calls.find((c) => c.method === "POST" && c.url === "/api/roots")?.body;
    expect(sent).toMatchObject({ is_intake: true, local_only: true });
  });
});
