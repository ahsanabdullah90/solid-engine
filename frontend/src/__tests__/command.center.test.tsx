import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import DropFileModal from "../components/DropFileModal";
import SystemAlertsPanel from "../components/SystemAlertsPanel";
import DashboardPage from "../pages/DashboardPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const folder = (over: Record<string, unknown> = {}) => ({
  id: "r1",
  name: "Scans",
  root_path: "/x/scans",
  enabled: true,
  local_only: true,
  processing_level: "full",
  folder_levels: {},
  ignore_globs: [],
  ...over,
});

const summary = {
  total_assets: 7,
  linked_count: 2,
  missing_count: 0,
  inbox_count: 1,
  quarantined_count: 0,
  pending_proposals: 3,
  open_duplicate_groups: 0,
  reclaimable_bytes: 0,
  total_roots: 1,
  total_projects: 0,
};

const page = {
  "GET /api/dashboard/summary": () => summary,
  "GET /api/gpu/status": () => ({ enabled: true, device_name: "CPU", loaded_models: [], vram_total_mb: 0, vram_used_mb: 0 }),
  "GET /api/usage/today": () => ({ today_spend_usd: 0, daily_cap_usd: 2, remaining_usd: 2 }),
  "GET /api/roots": () => [folder()],
};

describe("Command Center when questions fail", () => {
  it("claims nothing: no zeros, no 'none', no green tick", async () => {
    mockFetchRoutes({}); // every route answers 404
    renderWithClient(<DashboardPage />);

    expect(await screen.findByText("Your folders could not be loaded.")).toBeTruthy();
    expect(await screen.findByText(/Could not load the alerts/)).toBeTruthy();
    expect(await screen.findByText(/Could not load the drives/)).toBeTruthy();
    expect(await screen.findByText(/Could not load the backup history/)).toBeTruthy();
    expect(await screen.findByText(/Could not load the expiry dates/)).toBeTruthy();
    for (const claim of [
      /No folders watched yet/,
      /No unresolved crashes/,
      /No drives detected yet/,
      /No backup recorded yet/,
      /expiring in the next 90 days/,
      /0 missing/,
    ]) {
      expect(screen.queryByText(claim)).toBeNull();
    }
    for (const pause of screen.getAllByRole<HTMLButtonElement>("button", { name: /Pause everything/ })) {
      expect(pause.disabled).toBe(true);
    }
  });

  it("keeps the folders when a later question fails, says so, and locks their buttons", async () => {
    let down = false;
    mockFetchRoutes({
      ...page,
      "GET /api/roots": () => (down ? { status: 500, body: { detail: "database is away" } } : [folder()]),
    });
    renderWithClient(<DashboardPage />);
    const pause = await screen.findByRole<HTMLButtonElement>("button", { name: "Pause" });
    expect(pause.disabled).toBe(false);

    down = true;
    fireEvent.click(screen.getByRole("button", { name: /Refresh Telemetry/ }));

    expect(await screen.findByText(/What you see may be old/)).toBeTruthy();
    expect(screen.getByText("Scans")).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Pause" }).disabled).toBe(true);
  });

  it("says why an alert could not be resolved", async () => {
    mockFetchRoutes({
      "GET /api/incidents": () => [
        { id: "i1", service: "worker", severity: "ERROR", error_code: "X", message: "It broke", retry_count: 0, shared: { message: "It broke", traceback: null, context: {} } },
      ],
      "POST /api/incidents/i1/resolve": () => ({ status: 500, body: { detail: "database is away" } }),
    });
    renderWithClient(<SystemAlertsPanel />);
    fireEvent.click(await screen.findByRole("button", { name: /Mark Resolved/ }));
    expect(await screen.findByText(/Could not resolve this alert: .*database is away/)).toBeTruthy();
    expect(screen.getByText("It broke")).toBeTruthy();
  });
});

describe("Dropping files", () => {
  it("never switches to another folder by itself when the chosen one goes", async () => {
    let folders = [folder(), folder({ id: "r2", name: "Other", root_path: "/x/other" })];
    mockFetchRoutes({ "GET /api/roots": () => folders });
    const { client } = renderWithClient(<DropFileModal open onClose={() => undefined} />);
    const destination = await screen.findByLabelText<HTMLSelectElement>(/Destination/);
    await waitFor(() => expect(destination.value).toBe("r1"));

    folders = [folders[1]]; // the chosen folder was paused or removed
    await client.invalidateQueries();

    await waitFor(() => expect(screen.getByLabelText<HTMLSelectElement>(/Destination/).value).toBe(""));
    expect(screen.getByRole<HTMLButtonElement>("button", { name: /Copy & Ingest/ }).disabled).toBe(true);
  });
});

describe("Quick Scan", () => {
  it("does not call a folder scanned when the scan was blocked", async () => {
    mockFetchRoutes({
      ...page,
      "POST /api/roots/r1/reconcile": () => ({ root_id: "r1", stats: { scanned: 0, missing: 0, blocked: "marker" } }),
    });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: /Quick Scan/ }));
    expect(await screen.findByText("Scanned 0 watched folders. 1 could not be scanned: see the alerts on Command Center.")).toBeTruthy();
  });
});
