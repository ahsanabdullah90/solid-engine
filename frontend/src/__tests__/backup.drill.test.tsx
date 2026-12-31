import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import BackupOverdueBanner from "../components/BackupOverdueBanner";
import RestoreDrillCard from "../components/RestoreDrillCard";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const status = {
  enabled: true,
  next_due_at: null,
  waiting_since: "2026-11-01T10:00:00Z",
  could_not: { at: "2026-12-01T10:00:00Z", why: "The backup folder is not there." },
  stuck: true,
  left_over: null,
  result: {
    tested_at: "2026-10-20T10:00:00Z",
    passed: false,
    damaged: true,
    reason: "Damage was found.",
    files: { good: 19, damaged: 1 },
    damaged_names: ["D:\\Papers\\plan.txt"],
  },
};

describe("the weekly restore test card", () => {
  it("says when it could not be done, that it is stuck, and names damaged files", async () => {
    mockFetchRoutes({ "GET /api/backup/drill": () => status });
    renderWithClient(<RestoreDrillCard scheduled onRan={() => {}} />);
    expect((await screen.findByRole("alert")).textContent).toContain("not verified");
    expect(screen.getByText(/The backup folder is not there/).textContent).toContain("Could not be done on");
    expect(screen.getByText("D:\\Papers\\plan.txt")).toBeTruthy();
    expect(screen.getByText(/Damage found/)).toBeTruthy();
  });

  it("shows why Test now did not run", async () => {
    const onRan = vi.fn();
    mockFetchRoutes({
      "GET /api/backup/drill": () => ({ ...status, stuck: false, could_not: null, result: null }),
      "POST /api/backup/drill/run": () => ({ passed: null, message: "It does not run on battery." }),
    });
    renderWithClient(<RestoreDrillCard scheduled={false} onRan={onRan} />);
    await screen.findByText("No result yet.");
    fireEvent.click(screen.getByRole("button", { name: "Test now" }));
    expect(await screen.findByText("It does not run on battery.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /WEEKLY/ })).toBeNull();
    expect(onRan).toHaveBeenCalled();
  });
});

describe("the warning on every page", () => {
  it("warns when only the restore test has been impossible for weeks", async () => {
    mockFetchRoutes({
      "GET /api/backup/health": () => ({
        overdue: false,
        damaged: false,
        drill_stuck: true,
        last_verified_at: "2026-12-29T10:00:00Z",
      }),
    });
    renderWithClient(<BackupOverdueBanner onOpenBackups={() => {}} />);
    expect((await screen.findByRole("alert")).textContent).toContain("four weeks");
  });
});
