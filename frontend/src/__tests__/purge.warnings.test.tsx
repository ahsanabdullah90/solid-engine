import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import PersonalVaultPanel from "../components/PersonalVaultPanel";
import StorageQuarantinePanel from "../components/StorageQuarantinePanel";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const WARNINGS = [
  "No other copy of this file was found outside quarantine.",
  "The other copy has changed or is gone since the last scan.",
  "Another copy is on a drive that is not connected, so it cannot be checked.",
  "This is a near duplicate: the file that was kept is not the same, so this may be the only copy of this version.",
];

const item = (n: number) => ({
  asset_id: `a${n}`,
  filename: `file${n}.txt`,
  quarantine_path: `/q/file${n}.txt`,
  size_bytes: 10,
  age_days: 40,
  is_expired: true,
  quarantined_at: "2026-01-01T00:00:00Z",
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Emptying quarantine", () => {
  it("shows each only-copy warning, sends only the seen ids, and says what was left", async () => {
    const calls = mockFetchRoutes({
      "GET /api/analytics/storage": () => ({
        by_project: [],
        by_category: [],
        by_extension: [],
        cold_files: [],
      }),
      "GET /api/quarantine/queue": () => ({
        retention_days: 30,
        total_items: 4,
        total_bytes: 40,
        expired_bytes: 40,
        items: [1, 2, 3, 4].map(item),
      }),
      "POST /api/quarantine/purge-preview": (call) => {
        const ids = (call.body as { asset_ids: string[] }).asset_ids;
        return {
          purgeable_count: ids.length,
          purgeable_bytes: 10 * ids.length,
          only_copy_count: ids.length,
          items: ids.map((id) => ({
            asset_id: id,
            filename: `file${id.slice(1)}.txt`,
            only_copy_warning: WARNINGS[Number(id.slice(1)) - 1],
          })),
        };
      },
      "POST /api/quarantine/purge": () => ({
        purged: ["a1", "a2", "a3"],
        missing: [],
        freed_bytes: 30,
        skipped: [{ asset_id: "a4", reason: WARNINGS[1] }],
      }),
    });

    renderWithClient(<StorageQuarantinePanel />);
    await screen.findByText("file4.txt");
    screen.getAllByRole("checkbox").forEach((box) => fireEvent.click(box));
    for (const warning of WARNINGS) await screen.findByText(new RegExp(warning.slice(0, 40)));

    fireEvent.change(screen.getByPlaceholderText("PERMANENTLY_PURGE"), {
      target: { value: "PERMANENTLY_PURGE" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Purge Permanently/i }));

    await screen.findByText(/Left file4\.txt: The other copy has changed/);
    const purge = calls.find((c) => c.url === "/api/quarantine/purge");
    expect(purge?.body).toMatchObject({ acknowledged_ids: ["a1", "a2", "a3", "a4"] });
    // The file that was left stays selected, with its warning.
    await waitFor(() => {
      const last = calls.filter((c) => c.url === "/api/quarantine/purge-preview").pop();
      expect(last?.body).toEqual({ asset_ids: ["a4"] });
    });
  });

  const queueOf = (...ids: number[]) => ({
    retention_days: 30,
    total_items: ids.length,
    total_bytes: 10 * ids.length,
    expired_bytes: 0,
    items: ids.map(item),
  });
  const noUsage = { by_project: [], by_category: [], by_extension: [], cold_files: [] };
  const warned = (id: string) => ({
    purgeable_count: 1,
    purgeable_bytes: 10,
    only_copy_count: 1,
    items: [{ asset_id: id, filename: `file${id.slice(1)}.txt`, blocked: null, only_copy_warning: WARNINGS[0] }],
  });
  const typePhrase = () =>
    fireEvent.change(screen.getByPlaceholderText("PERMANENTLY_PURGE"), { target: { value: "PERMANENTLY_PURGE" } });
  const purgeButton = () => screen.getByRole("button", { name: /Purge Permanently/i }) as HTMLButtonElement;

  it("cannot purge before the warnings for the selection are loaded, or if they cannot be", async () => {
    let answer: (value: unknown) => void = () => undefined;
    mockFetchRoutes({
      "GET /api/analytics/storage": () => noUsage,
      "GET /api/quarantine/queue": () => queueOf(1, 2),
      "POST /api/quarantine/purge-preview": () => new Promise((resolve) => (answer = resolve)),
    });
    renderWithClient(<StorageQuarantinePanel />);
    await screen.findByText("file1.txt");
    fireEvent.click(screen.getAllByRole("checkbox")[0]);
    typePhrase();
    expect(purgeButton().disabled).toBe(true);

    answer(warned("a1"));
    await waitFor(() => expect(purgeButton().disabled).toBe(false));

    fireEvent.click(screen.getAllByRole("checkbox")[1]); // the selection changes: check again
    expect(purgeButton().disabled).toBe(true);
    answer({ status: 500, body: { detail: "The check failed." } });
    await screen.findByText(/nothing can be purged: The check failed\./);
    expect(purgeButton().disabled).toBe(true);
  });

  it("asks for the phrase again when the selection changes", async () => {
    mockFetchRoutes({
      "GET /api/analytics/storage": () => noUsage,
      "GET /api/quarantine/queue": () => queueOf(1, 2),
      "POST /api/quarantine/purge-preview": () => warned("a1"),
    });
    renderWithClient(<StorageQuarantinePanel />);
    await screen.findByText("file1.txt");
    fireEvent.click(screen.getAllByRole("checkbox")[0]);
    typePhrase();
    await waitFor(() => expect(purgeButton().disabled).toBe(false));

    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    await screen.findByText(/can be deleted for good/); // the warnings for both are in
    expect((screen.getByPlaceholderText("PERMANENTLY_PURGE") as HTMLInputElement).value).toBe("");
    expect(purgeButton().disabled).toBe(true);
    typePhrase();
    await waitFor(() => expect(purgeButton().disabled).toBe(false));
  });

  it("says the list may be old when a refresh fails, and stops purging", async () => {
    let down = false;
    mockFetchRoutes({
      "GET /api/analytics/storage": () => noUsage,
      "GET /api/quarantine/queue": () => (down ? { status: 503, body: { detail: "Stopped." } } : queueOf(1)),
      "POST /api/quarantine/purge-preview": () => warned("a1"),
    });
    const { client } = renderWithClient(<StorageQuarantinePanel />);
    await screen.findByText("file1.txt");
    fireEvent.click(screen.getByRole("checkbox"));
    typePhrase();
    await waitFor(() => expect(purgeButton().disabled).toBe(false));

    down = true;
    await client.invalidateQueries({ queryKey: ["quarantine"] });
    expect((await screen.findByRole("alert")).textContent).toContain("What you see may be old.");
    expect(screen.getByText("file1.txt")).toBeTruthy();
    expect(purgeButton().disabled).toBe(true);
  });

  it("says when a sealed file was not opened before its readable copy is removed", async () => {
    const note = "Opening it with your age key was not tested.";
    mockFetchRoutes({
      "GET /api/vault/status": () => ({ unlocked: true, seconds_remaining: 900 }),
      "GET /api/vault/items": () => [],
      "GET /api/vault/candidates": () => [],
      "GET /api/vault/readable-originals": () => ({
        hold_days: 7,
        items: [
          {
            vault_item_id: "v1",
            filename: "passport.pdf",
            size_bytes: 10,
            age_days: 8,
            hold_days: 7,
            days_left: 0,
            ready: true,
            note,
          },
        ],
      }),
    });

    renderWithClient(<PersonalVaultPanel />);
    await screen.findByText(note);
  });
});
