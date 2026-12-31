import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import FolderCopies from "../components/FolderCopies";

describe("copies of each watched folder", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("says plainly when the only copy is on the same drive", async () => {
    vi.spyOn(api, "backupFolders").mockResolvedValue([
      {
        name: "Letters",
        verdict: "same_drive_only",
        note: null,
        copies: [{ kind: "same_drive", made_at: new Date().toISOString(), complete: true, old: false, damaged: false, gone: false }],
      },
    ]);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <FolderCopies />
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/does not help if the drive fails/)).toBeTruthy();
    expect(screen.getByText(/On the same drive as the files, less than a day ago/)).toBeTruthy();
  });
});
