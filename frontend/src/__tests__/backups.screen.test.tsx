import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createQueryClient } from "../api/queryClient";
import BackupsPage from "../pages/BackupsPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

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
    renderWithClient(<BackupsPage />);
    await screen.findByText(/Last snapshot/);
    expect([good("Local copy"), good("Off-site (restic)")]).toEqual(marks);
  });
});

describe("the last backup and the last restore test", () => {
  const screenWith = (extra: object, more: object = {}) =>
    mockFetchRoutes({
      ...routes(true, "ok"),
      "GET /api/backup/status": () => ({
        configured_target: "D:\\B",
        restic_repository_configured: false,
        restic_offsite: false,
        available_tools: {},
        ...extra,
      }),
      ...more,
    });

  it("says a restore test was never run, and offers nothing that can be restored", async () => {
    screenWith({ last_backup: { created_at: "2026-01-02T04:00:00Z", status: "partial" }, last_restore_test: null });
    renderWithClient(<BackupsPage />);
    await screen.findByText("Never run");
    expect(screen.getByText(/Partial: something was left out/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/can be restored/i);
  });

  it("shows a failed test, and that a newer backup is not tested", async () => {
    screenWith({
      last_backup: { created_at: "2026-01-03T04:00:00Z", status: "ok" },
      last_restore_test: { tested_at: "2026-01-02T05:00:00Z", passed: false, backup_created_at: "2026-01-02T04:00:00Z" },
    });
    renderWithClient(<BackupsPage />);
    await screen.findByText(/· Failed/);
    expect(screen.getByText("The latest backup has not been tested.")).toBeTruthy();
  });

  it("keeps what is being typed, and locks the actions after a failed refresh", async () => {
    let failing = false;
    screenWith(
      { last_backup: null, last_restore_test: null, keep_db_copies: 14 },
      {
        "GET /api/backup/status": () =>
          failing
            ? { status: 500, body: { detail: "no database" } }
            : { configured_target: "D:\\B", restic_repository_configured: false, restic_offsite: false, available_tools: {} },
      }
    );
    const client = createQueryClient();
    renderWithClient(<BackupsPage />, client);
    const field = await screen.findByDisplayValue<HTMLInputElement>("D:\\B");
    fireEvent.change(field, { target: { value: "E:\\half" } });
    failing = true;
    await client.invalidateQueries({ queryKey: ["backups"] });
    await screen.findByText(/What you see may be old/);
    expect(field.value).toBe("E:\\half");
    expect(screen.getAllByRole<HTMLButtonElement>("button", { name: "Save" })[0].disabled).toBe(true);
  });
});
