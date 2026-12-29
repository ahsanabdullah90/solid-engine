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

const localCopy = (status: string, database_only = false, place: string | null = "D:\\B") => ({
  created_at: "2026-01-02T04:00:00Z",
  status,
  database_only,
  place,
});

const offsiteCopy = (status: string, more: object = {}) => ({
  created_at: "2026-01-02T04:00:00Z",
  status,
  offsite: true,
  sent: true,
  with_database: true,
  ...more,
});

const routes = (local_copy: object | null, offsite_copy: object | null) => ({
  "GET /api/modules": () => ({ modules: [] }),
  "GET /api/backup/status": () => ({
    configured_target: "E:\\Chosen since",
    restic_repository_configured: true,
    restic_offsite: true,
    restic_set_up: true,
    available_tools: {},
    local_copy,
    offsite_copy,
  }),
  "GET /api/backup/schedules": () => [],
  "GET /api/backup/snapshots": () => [snapshot("BACKUP_SNAPSHOT", "ok")],
  "GET /api/backup/target/suggestions": () => ({ drives: [], cloud_folders: [] }),
});

const card = (label: string) => screen.getByText(label).closest<HTMLElement>(".surface-card")!;
const good = (label: string) => card(label).querySelector("svg")!.classList.contains("text-emerald-400");

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the three copies", () => {
  it.each([
    ["an ok run", localCopy("ok"), offsiteCopy("ok"), [true, true]],
    ["a partial run", localCopy("partial"), offsiteCopy("partial"), [false, false]],
    ["a failed run", localCopy("failed"), offsiteCopy("failed"), [false, false]],
    ["a repository on a drive", localCopy("ok"), offsiteCopy("ok", { offsite: false }), [true, false]],
    ["a run to a cloud place", localCopy("ok", true, null), offsiteCopy("ok"), [false, true]],
    ["a run that sent nothing", localCopy("ok", true, null), offsiteCopy("partial", { sent: false }), [false, false]],
    ["no run yet", null, null, [false, false]],
  ])("%s is marked as it is", async (_name, local, offsite, marks) => {
    mockFetchRoutes(routes(local, offsite));
    renderWithClient(<BackupsPage />);
    await screen.findByText("Current folder:", { exact: false });
    await screen.findAllByText("E:\\Chosen since");
    expect([good("Local copy"), good("Off-site (restic)")]).toEqual(marks);
  });

  it("names where the run put the copy, not the folder chosen since", async () => {
    mockFetchRoutes(routes(localCopy("ok"), offsiteCopy("ok", { with_database: false })));
    renderWithClient(<BackupsPage />);
    await screen.findByText(/Last snapshot/);
    expect(card("Local copy").textContent).toContain("D:\\B");
    expect(card("Local copy").textContent).not.toContain("Chosen since");
    expect(card("Off-site (restic)").textContent).toContain("without the database");
  });

  it("says why a run failed", async () => {
    mockFetchRoutes({
      ...routes(null, null),
      "GET /api/backup/schedules": () => [
        { id: "s1", name: "Nightly", kind: "FULL_BACKUP", cadence: "DAILY", hour: 4, minute: 0, weekday: 0, enabled: true },
      ],
      "POST /api/backup/schedules/s1/run": () => ({
        status: "failed",
        reason: "No backup place is chosen.",
        error: "It took longer than 5 minutes and was stopped.",
      }),
    });
    renderWithClient(<BackupsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Run now/ }));
    await screen.findByText(/Nightly: failed \(No backup place is chosen\. It took longer than 5 minutes/);
  });
});

describe("versioned backups after the backup folder changed", () => {
  it("offers to set them up there, and asks for no new key to be written down", async () => {
    mockFetchRoutes({
      ...routes(null, null),
      "GET /api/backup/status": () => ({
        configured_target: "F:\\New",
        restic_set_up: false,
        restic_repository_configured: true,
        restic_offsite: false,
        available_tools: { restic: true },
      }),
      "POST /api/backup/restic/setup": () => ({
        repository: "F:\\New\\desk-aaaaaa\\solid-engine-restic",
        recovery_key: null,
        message: "The recovery key you already have opens them.",
      }),
    });
    renderWithClient(<BackupsPage />);
    await screen.findByText(/not set up in this folder yet\. Your files are not backed up/);
    fireEvent.click(await screen.findByRole("button", { name: "Set up versioned backups here" }));
    await screen.findByText("The recovery key you already have opens them.");
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("the last backup and the last restore test", () => {
  const screenWith = (extra: object, more: object = {}) =>
    mockFetchRoutes({
      ...routes(localCopy("ok"), offsiteCopy("ok")),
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

  it("names the files an incomplete backup could not read, and where the repository is", async () => {
    screenWith({
      restic_repository: "F:\\B\\desk-aaaaaa\\solid-engine-restic",
      last_backup: {
        created_at: "2026-01-02T04:00:00Z",
        status: "incomplete",
        unread_files: 12,
        unread_paths: ["C:\\Data\\open.pst", "C:\\Data\\lock.db"],
      },
      last_restore_test: null,
    });
    renderWithClient(<BackupsPage />);
    await screen.findByText("C:\\Data\\open.pst");
    expect(screen.getByText("C:\\Data\\lock.db")).toBeTruthy();
    expect(screen.getByText(/and 10 more\./)).toBeTruthy();
    expect(screen.getByText("F:\\B\\desk-aaaaaa\\solid-engine-restic")).toBeTruthy();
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

describe("the backup places", () => {
  it("says what each place is, warns before a cloud folder, and calls no unset restic job active", async () => {
    mockFetchRoutes({
      ...routes(null, null),
      "GET /api/backup/status": () => ({ configured_target: null, restic_set_up: false, available_tools: {} }),
      "GET /api/backup/schedules": () => [
        { id: "s2", name: "Weekly check", kind: "RESTIC_CHECK", cadence: "WEEKLY", hour: 5, minute: 0, weekday: 6, enabled: true },
      ],
      "GET /api/backup/target/suggestions": () => ({
        drives: [{ path: "E:\\", label: "USB", removable: true, free_bytes: 1024, total_bytes: 2048 }],
        cloud_folders: [{ name: "Google Drive", path: "G:\\" }],
      }),
    });
    renderWithClient(<BackupsPage />);

    expect(await screen.findByRole("button", { name: /USB \(E:\\\) · Drive, .* free/ })).toBeTruthy();
    expect((await screen.findByRole<HTMLButtonElement>("button", { name: "NOT SET UP" })).disabled).toBe(true);
    expect(screen.queryByText("ACTIVE")).toBeNull();
    expect(screen.queryByText(/This is a cloud folder/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Google Drive .* Cloud folder, encrypted only/ }));
    expect(screen.getByText(/Nothing is sent to it until versioned backups are set up/)).toBeTruthy();
  });
});
