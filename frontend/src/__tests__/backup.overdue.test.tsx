import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import BackupOverdueBanner from "../components/BackupOverdueBanner";

const show = () =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BackupOverdueBanner onOpenBackups={() => {}} />
    </QueryClientProvider>,
  );

describe("overdue backup warning", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("warns, and offers no way to close it", async () => {
    vi.spyOn(api, "backupHealth").mockResolvedValue({ overdue: true, damaged: false, drill_stuck: false, last_verified_at: null });
    show();
    expect((await screen.findByRole("alert")).textContent).toContain("No backup has been verified yet.");
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Open Backups"]);
  });

  it("says nothing while a recent backup is verified", async () => {
    const asked = vi.spyOn(api, "backupHealth").mockResolvedValue({ overdue: false, damaged: false, drill_stuck: false, last_verified_at: null });
    show();
    await vi.waitFor(() => expect(asked).toHaveBeenCalled());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says when the check found damage", async () => {
    vi.spyOn(api, "backupHealth").mockResolvedValue({ overdue: false, damaged: true, drill_stuck: false, last_verified_at: null });
    show();
    expect((await screen.findByRole("alert")).textContent).toContain("The last check found damage in your backup.");
  });
});
