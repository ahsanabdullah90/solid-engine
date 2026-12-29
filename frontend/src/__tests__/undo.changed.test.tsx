import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import AuditDrawer from "../components/AuditDrawer";
import InboxAuditPage from "../pages/InboxAuditPage";
import { mockFetchRoutes, renderWithClient, type RecordedFetchCall } from "./testUtils";

const entry = {
  id: "l1",
  action_type: "MOVE",
  source_path: "/in/b.pdf",
  dest_path: "/docs/b.pdf",
  sha256_before: "x",
  sha256_after: "x",
  reversible: true,
  reverted_at: null,
  created_at: "2026-01-01T00:00:00Z",
};
const refusal = { detail: "File changed since it was moved, so it is not undone: /docs/b.pdf", current_sha256: "y" };

const api = (rollback: (call: RecordedFetchCall) => unknown) =>
  mockFetchRoutes({
    "GET /api/proposals": () => [],
    "GET /api/audit": () => [entry],
    "GET /api/rules": () => [],
    "POST /api/audit/l1/rollback": rollback,
  });
const changedFile = () =>
  api((call) => (call.body ? { ...entry, reverted_at: "2026-01-02T00:00:00Z" } : { status: 409, body: refusal }));
const posts = (calls: RecordedFetchCall[]) => calls.filter((c) => c.method === "POST").map((c) => c.body);
const second = "Move the current version back";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe.each([
  ["the Inbox audit table", () => <InboxAuditPage />],
  ["the audit drawer", () => <AuditDrawer open onClose={() => {}} />],
])("undoing a changed file from %s", (_name, screenOf) => {
  it("refuses first, then moves the current version back from its own button", async () => {
    const calls = changedFile();
    const ask = vi.spyOn(window, "confirm").mockReturnValue(true);
    renderWithClient(screenOf());
    const rollback = await screen.findByRole("button", { name: "Rollback" });
    expect(screen.queryByRole("button", { name: second })).toBeNull();

    fireEvent.click(rollback);
    await screen.findByText(/File changed since it was moved/);
    fireEvent.click(await screen.findByRole("button", { name: second }));

    await screen.findByText(/back in its original place|restored to its original location/);
    expect(posts(calls)).toEqual([undefined, { accept_sha256: ["y"] }]);
    expect(ask).toHaveBeenLastCalledWith(expect.stringContaining("The file changed after it was moved"));
  });

  it("moves nothing when the owner says no", async () => {
    const calls = changedFile();
    const ask = vi.spyOn(window, "confirm").mockReturnValue(true);
    renderWithClient(screenOf());
    fireEvent.click(await screen.findByRole("button", { name: "Rollback" }));
    const button = await screen.findByRole("button", { name: second });
    ask.mockReturnValue(false);

    fireEvent.click(button);

    expect(posts(calls)).toEqual([undefined]);
  });

  it("offers no second button for any other refusal", async () => {
    api(() => ({ status: 400, body: { detail: "Cannot undo: another file is now at /in/b.pdf." } }));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderWithClient(screenOf());

    fireEvent.click(await screen.findByRole("button", { name: "Rollback" }));

    await screen.findByText(/another file is now at/);
    expect(screen.queryByRole("button", { name: second })).toBeNull();
  });
});
