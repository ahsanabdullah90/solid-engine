import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SealedBackupCopies } from "../components/SealedBackupCopies";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const copy = (at: string, kind: string, same_content: boolean) => ({
  at,
  kind,
  same_content,
  sha256: `sha-of-${at}`,
  size_bytes: 10,
});

describe("Readable copies of sealed files in the backup", () => {
  it("lists only on request, ticks the sealed content and asks twice before deleting", async () => {
    const calls = mockFetchRoutes({
      "GET /api/vault/backup-copies": () => ({
        problem: null,
        files: [
          {
            vault_item_id: "v1",
            filename: "passport.pdf",
            copies: [copy("roots/a/passport.pdf", "old_place", true), copy("earlier/1/passport.pdf", "earlier", false)],
            also_under: ["scan.pdf"],
          },
        ],
        left_out: ["old.pdf: a file is at its old place again."],
      }),
      "POST /api/vault/backup-copies/remove": () => ({
        removed: 1,
        freed_bytes: 10,
        kept: [{ filename: "id.pdf", reason: "It changed." }],
      }),
    });

    renderWithClient(<SealedBackupCopies queryKey={["vault", "content", "backup-copies"]} />);
    expect(calls.length).toBe(0);
    fireEvent.click(screen.getByText("Look for readable copies"));

    const boxes = (await screen.findAllByRole("checkbox")) as HTMLInputElement[];
    expect(boxes.map((b) => b.checked)).toEqual([true, false]);
    expect(screen.getByText(/other names, which are left alone: scan.pdf/)).toBeTruthy();
    fireEvent.click(screen.getByText("Delete 1 from the backup"));
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    expect(screen.getByText("old.pdf: a file is at its old place again.")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    // A version the sealed file does not hold is named as such again before it is deleted.
    fireEvent.click(boxes[1]);
    fireEvent.click(screen.getByText("Delete 2 from the backup"));
    expect(screen.getByRole("alert").textContent).toContain("1 of these holds other content");
    fireEvent.click(boxes[1]);
    fireEvent.click(screen.getByText("Delete 1 from the backup"));
    fireEvent.click(screen.getByText("Click again to delete 1 for good"));

    await screen.findByText("1 copy deleted from the backup (10 B freed).");
    expect(screen.getByText("id.pdf: It changed.")).toBeTruthy();
    await waitFor(() => expect(calls.filter((c) => c.method === "GET").length).toBe(2));
    const sent = calls.find((c) => c.method === "POST");
    expect(sent?.url).toBe("/api/vault/backup-copies/remove");
  });

  it("says why nothing at the place can be touched", async () => {
    mockFetchRoutes({
      "GET /api/vault/backup-copies": () => ({ problem: "The backup drive is not there.", files: [], left_out: [] }),
    });

    renderWithClient(<SealedBackupCopies queryKey={["vault", "content", "backup-copies"]} />);
    fireEvent.click(screen.getByText("Look for readable copies"));

    expect(await screen.findByText("The backup drive is not there.")).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });
});
