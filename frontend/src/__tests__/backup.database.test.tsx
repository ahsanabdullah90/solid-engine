import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import BackupsPage from "../pages/BackupsPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const warning = "The database was not sent: this backup place is in the cloud and is not encrypted.";

function status(extra: Record<string, unknown>) {
  return {
    "GET /api/backup/status": () => ({
      configured_target: "gdrive:Backups",
      restic_repository_configured: false,
      available_tools: {},
      ...extra,
    }),
    "GET /api/backup/schedules": () => [],
    "GET /api/backup/snapshots": () => [],
    "GET /api/backup/target/suggestions": () => ({ drives: [], cloud_folders: [] }),
  };
}

describe("BackupsPage and the database in a cloud place", () => {
  it("says the database was not sent and that old plain copies are still there", async () => {
    mockFetchRoutes(
      status({
        cloud_warning: warning,
        plain_copies_in_cloud: ["gdrive:Backups/db_snapshots", "gdrive:Backups/roots/taxes-1a2b"],
        sizes: {
          database: { count: 3, bytes: 12, on_this_computer: true },
          files: { bytes: null, reason: null },
          plain_dumps_in_cloud: 2,
        },
      }),
    );
    renderWithClient(<BackupsPage />);
    await screen.findByText(warning);
    await screen.findByText(/roots\/taxes-1a2b.*Look inside each folder/);
    await screen.findByText(/Database copies on this computer: 3/);
  });

  it("shows no warning for a local drive", async () => {
    mockFetchRoutes(
      status({
        configured_target: "D:\\Backups",
        cloud_warning: null,
        sizes: { database: { count: 3, bytes: 12 }, files: { bytes: 5, reason: null } },
      }),
    );
    renderWithClient(<BackupsPage />);
    await screen.findByText(/Database copies: 3/);
    expect(screen.queryByText(/unencrypted database/)).toBeNull();
  });
});
