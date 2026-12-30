import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import BackupRunningLine from "../components/BackupRunningLine";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("a running backup", () => {
  it("is shown with how far it is, and nothing is shown when none runs", async () => {
    mockFetchRoutes({
      "GET /api/backup/running": () => ({
        running: { since: "2026-12-01T10:00:00Z", percent: 41.5, files_done: 10, total_files: 30 },
      }),
    });
    renderWithClient(<BackupRunningLine onEnd={() => {}} />);
    const line = await screen.findByRole("status");
    expect(line.textContent).toContain("41.5% done (10 of 30 files)");

    cleanup();
    mockFetchRoutes({ "GET /api/backup/running": () => ({ running: null }) });
    renderWithClient(<BackupRunningLine onEnd={() => {}} />);
    expect(screen.queryByRole("status")).toBeNull();
  });
});
