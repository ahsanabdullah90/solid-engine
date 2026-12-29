import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import WorkloadPanel from "../components/WorkloadPanel";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const base = {
  paused: false,
  schedule: "idle",
  approval_mode: "manual",
  run_now_until: null,
  state: "waiting",
  reason: "Waiting for the PC to be idle",
  waiting_to_read: 12,
  listed_only: 3,
  read: 40,
  checked_at: null,
  full_drive: null,
};

describe("WorkloadPanel", () => {
  it("shows the waiting reason and counts, and saves a schedule change", async () => {
    const calls = mockFetchRoutes({
      "GET /api/workload": () => base,
      "PATCH /api/workload": (c) => ({ ...base, ...(c.body as object) }),
    });

    renderWithClient(<WorkloadPanel />);

    await screen.findByText("Waiting for the PC to be idle");
    expect(screen.getByText("12 waiting to be read · 40 read · 3 listed only")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Schedule"), { target: { value: "night" } });

    await screen.findByDisplayValue("Only at night (10 PM–7 AM)");
    const patch = calls.find((c) => c.method === "PATCH" && c.url === "/api/workload");
    expect(patch?.body).toEqual({ schedule: "night" });
  });

  it("says which full drive stopped the reading and sorting", async () => {
    mockFetchRoutes({ "GET /api/workload": () => ({ ...base, full_drive: "D:\\" }) });

    renderWithClient(<WorkloadPanel />);

    const line = await screen.findByRole("alert");
    expect(line.textContent).toContain("drive D:\\ is full");
  });
});
