import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createLiveRefresh, EVENT_GROUPS } from "../api/liveEvents";
import { createQueryClient } from "../api/queryClient";
import { CloudReconciliationPanel } from "../components/CloudReconciliationPanel";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const status = (remotes: string[] = ["gdrive"]) => ({
  rclone_available: true,
  rclone_remotes: remotes,
  gdrive_oauth_configured: false,
  counts: { NEEDS_UPLOAD: 1 },
  reclaimable_bytes: 0,
  bytes_by_state: {},
});

const record = (id: string, state: string, filename: string) => ({
  id,
  remote_name: "gdrive",
  asset_id: "a1",
  state,
  filename,
  local_path: `/demo/${filename}`,
  remote_path: filename,
  local_size_bytes: 10,
  remote_size_bytes: null,
  safe_to_offload: state === "SYNCED_VERIFIED",
  offloaded_quarantine_path: null,
  reason: null,
  reconciled_at: "2026-01-01T00:00:00Z",
});

const button = (name: RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Cloud offload", () => {
  it("says on a moved computer what is already there before anything is sent", async () => {
    const none = { files: 0, bytes: 0 };
    mockFetchRoutes({
      "GET /api/cloud/status": () => ({
        ...status(),
        moved: { already_there: { files: 4, bytes: 2048 }, not_there: none, no_checksum: none, old_place_listed: false },
      }),
      "GET /api/cloud/reconciliation": () => [],
    });
    renderWithClient(<CloudReconciliationPanel />);
    expect(await screen.findByText(/Already in the cloud from before: 4 files/)).toBeTruthy();
    expect(screen.getByText(/Check the subfolder above/)).toBeTruthy();
  });

  it("sends the subfolder to both steps of the check", async () => {
    const calls = mockFetchRoutes({
      "GET /api/cloud/status": () => status(),
      "GET /api/cloud/reconciliation": () => [],
      "POST /api/cloud/index": () => ({ indexed_files: 0 }),
      "POST /api/cloud/reconcile": () => ({ reclaimable_bytes: 0 }),
    });
    renderWithClient(<CloudReconciliationPanel />);
    fireEvent.change(screen.getByPlaceholderText("Subfolder (optional)"), {
      target: { value: "Backup" },
    });
    fireEvent.click(button(/Sync & Reconcile/));
    await screen.findByText(/Reconciled against "gdrive"/);
    for (const url of ["/api/cloud/index", "/api/cloud/reconcile"]) {
      expect(calls.find((c) => c.url === url)?.body).toMatchObject({ folder_path: "Backup" });
    }
  });

  it("keeps a row locked until the list is loaded again after its action", async () => {
    let loads = 0;
    let release = () => {};
    mockFetchRoutes({
      "GET /api/cloud/status": () => status(),
      "GET /api/cloud/reconciliation": async () => {
        loads += 1;
        if (loads > 1) await new Promise<void>((done) => (release = done));
        return [record("r1", "NEEDS_UPLOAD", "new.txt")];
      },
      "POST /api/cloud/upload/r1": () => ({ status: 409, body: { detail: "Run the check again." } }),
    });
    renderWithClient(<CloudReconciliationPanel />);
    await screen.findByText("new.txt");
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    fireEvent.click(button(/Upload & Verify/));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("gdrive:new.txt"));
    expect(screen.queryByText("Run the check again.")).toBeNull();
    confirm.mockReturnValue(true);
    fireEvent.click(button(/Upload & Verify/));
    await screen.findByText("Run the check again.");
    await waitFor(() => expect(loads).toBe(2));
    expect(button(/Uploading/).disabled).toBe(true);
    release();
    await waitFor(() => expect(button(/Upload & Verify/).disabled).toBe(false));
  });

  it("locks the rows and says so when the list could not be loaded again", async () => {
    let loads = 0;
    mockFetchRoutes({
      "GET /api/cloud/status": () => status(),
      "GET /api/cloud/reconciliation": () => {
        loads += 1;
        return loads > 1
          ? { status: 500, body: { detail: "no database" } }
          : [record("r1", "SYNCED_VERIFIED", "kept.txt")];
      },
      "POST /api/cloud/offload/r1": () => ({ reclaimed_bytes: 10 }),
    });
    renderWithClient(<CloudReconciliationPanel />);
    await screen.findByText("kept.txt");
    fireEvent.click(button(/Safe Offload/));
    await screen.findByText(/Could not refresh \(no database\)/);
    screen.getByText(/moved local copy to quarantine/);
    await waitFor(() => expect(button(/Safe Offload/).disabled).toBe(true));
  });

  it("offers to read a file now when that is why it was not uploaded", async () => {
    const calls = mockFetchRoutes({
      "GET /api/cloud/status": () => status(),
      "GET /api/cloud/reconciliation": () => [record("r1", "NEEDS_UPLOAD", "new.txt")],
      "POST /api/cloud/upload/r1": () => ({
        status: 403,
        body: { detail: "Blocked: this file has to be read again first." },
      }),
      "POST /api/cloud/read-again/r1": () => ({ read: true, reason: null }),
    });
    renderWithClient(<CloudReconciliationPanel />);
    await screen.findByText("new.txt");
    vi.spyOn(window, "confirm").mockReturnValue(true);
    fireEvent.click(button(/Upload & Verify/));
    await screen.findByText(/has to be read again first/);
    await waitFor(() => expect(button(/Read this file now/).disabled).toBe(false));
    fireEvent.click(button(/Read this file now/));
    await screen.findByText(/Read in full. You can upload it now./);
    expect(calls.some((c) => c.url === "/api/cloud/read-again/r1")).toBe(true);
  });

  it("does not replace a remote name that was typed", async () => {
    mockFetchRoutes({
      "GET /api/cloud/status": () => status(["first", "second"]),
      "GET /api/cloud/reconciliation": () => [],
    });
    renderWithClient(<CloudReconciliationPanel />);
    const input = screen.getByPlaceholderText<HTMLInputElement>("Remote (e.g. gdrive)");
    await waitFor(() => expect(input.value).toBe("first"));
    fireEvent.change(input, { target: { value: "sec" } });
    await new Promise((done) => setTimeout(done, 50));
    expect(input.value).toBe("sec");
  });

  it("asks nothing of the cloud when an event arrives or the socket comes back", async () => {
    const calls = mockFetchRoutes({
      "GET /api/cloud/status": () => status(),
      "GET /api/cloud/reconciliation": () => [],
    });
    const client = createQueryClient();
    renderWithClient(<CloudReconciliationPanel />, client);
    await screen.findByText(/No comparison results/);
    const toCloud = () => calls.filter((c) => c.url.startsWith("/api/cloud")).length;
    const before = toCloud();
    vi.useFakeTimers();
    const live = createLiveRefresh(client);
    for (const type of [...Object.keys(EVENT_GROUPS), "SOMETHING_NEW"]) live.onEvent(type);
    live.onConnection(false);
    await vi.advanceTimersByTimeAsync(60_000);
    live.onConnection(true);
    await vi.advanceTimersByTimeAsync(10_000);
    live.stop();
    vi.useRealTimers();
    expect(toCloud()).toBe(before);
  });
});
