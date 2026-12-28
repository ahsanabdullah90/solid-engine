import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import BackupsPage from "../pages/BackupsPage";
import { mockFetchRoutes } from "./testUtils";

const snapshot = (action_type: string, status: string) => ({
  id: action_type,
  action_type,
  created_at: "2026-01-02T04:00:00Z",
  destination: "D:\\B",
  sha256: null,
  size_bytes: null,
  status,
  snapshot_id: null,
  projects: [],
  restore_test: null,
});

const routes = (offsite: boolean, status: string) => ({
  "GET /api/modules": () => ({ modules: [] }),
  "GET /api/backup/status": () => ({
    configured_target: "D:\\B",
    restic_repository_configured: true,
    restic_offsite: offsite,
    restic_set_up: true,
    available_tools: {},
  }),
  "GET /api/backup/schedules": () => [],
  "GET /api/backup/snapshots": () => [snapshot("BACKUP_SNAPSHOT", status), snapshot("RESTIC_SNAPSHOT", status)],
  "GET /api/backup/target/suggestions": () => ({ drives: [], cloud_folders: [] }),
});

const good = (label: string) =>
  screen.getByText(label).closest(".surface-card")!.querySelector("svg")!.classList.contains("text-emerald-400");

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the three copies", () => {
  it.each([
    ["ok", true, [true, true]],
    ["partial", true, [false, false]],
    ["failed", true, [false, false]],
    ["ok", false, [true, false]],
  ])("a %s backup with off-site %s is marked as it is", async (status, offsite, marks) => {
    mockFetchRoutes(routes(offsite, status));
    render(<BackupsPage />);
    await screen.findByText(/Last snapshot/);
    expect([good("Local copy"), good("Off-site (restic)")]).toEqual(marks);
  });
});
