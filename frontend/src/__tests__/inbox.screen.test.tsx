import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createQueryClient } from "../api/queryClient";
import AuditDrawer from "../components/AuditDrawer";
import { ModulesContext, type Modules } from "../components/useModules";
import InboxAuditPage from "../pages/InboxAuditPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const move = {
  id: "p1",
  asset_id: "a1",
  action_type: "MOVE",
  payload: { source_path: "/in/a.pdf", destination_path: "/docs/alpha/a.pdf" },
  reason: null,
  status: "PROPOSED",
  created_at: "2026-01-01T00:00:00Z",
};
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

const lists = (more: object = {}) =>
  mockFetchRoutes({
    "GET /api/proposals?status=PROPOSED": () => [move],
    "GET /api/proposals?status=FAILED": () => [],
    "GET /api/proposals?status=OUT_OF_DATE": () => [],
    "GET /api/proposals?status=EXPIRED": () => [],
    "GET /api/audit?limit=50": () => [entry],
    "GET /api/audit?limit=200": () => [entry],
    "GET /api/rules": () => [],
    ...more,
  });
const broken = () => ({ status: 500, body: {} });
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the Inbox when a list cannot be had", () => {
  it("never says nothing is waiting when the load failed", async () => {
    lists({ "GET /api/proposals?status=PROPOSED": broken, "GET /api/audit?limit=50": broken });
    renderWithClient(<InboxAuditPage />);
    await screen.findByText(/Could not load the approvals/);
    await screen.findByText(/Could not load the audit log/);
    expect(screen.queryByText(/No pending proposals/)).toBeNull();
  });

  it("keeps an old list, says so, and offers no action on it", async () => {
    lists();
    const client = createQueryClient();
    renderWithClient(<InboxAuditPage />, client);
    await screen.findByText("From: /in/a.pdf");
    await waitFor(() => expect(button("Approve").disabled).toBe(false));
    lists({ "GET /api/proposals?status=PROPOSED": broken });
    await act(() => client.invalidateQueries({ queryKey: ["proposals"] }));
    await screen.findByText(/Could not refresh the approvals/);
    expect(screen.getByText("From: /in/a.pdf")).toBeTruthy();
    expect(button("Approve").disabled).toBe(true);
    expect(button("Reject all").disabled).toBe(true);
  });
});

describe("an action in the Inbox", () => {
  it("leaves every button off until the lists are loaded again", async () => {
    let answer: (value: object) => void = () => {};
    const calls = lists({
      [`POST /api/proposals/${move.id}/decide`]: () => new Promise<object>((done) => (answer = done)),
    });
    renderWithClient(<InboxAuditPage />);
    await screen.findByText("From: /in/a.pdf");
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(button("Approve").disabled).toBe(true);
    expect(button("Reject").disabled).toBe(true);
    expect(button("Rollback").disabled).toBe(true);
    const listed = () => calls.filter((c) => c.url === "/api/proposals?status=PROPOSED").length;
    const before = listed();
    await act(async () => answer({ proposal_id: move.id, result: "EXECUTED" }));
    await screen.findByText(/approved and executed/);
    await waitFor(() => expect(button("Approve").disabled).toBe(false));
    expect(listed()).toBeGreaterThan(before);
  });
});

describe("an emptied destination", () => {
  it("cannot be approved, so the file is not moved to the suggestion no longer shown", async () => {
    const calls = lists();
    renderWithClient(<InboxAuditPage />);
    const box = await screen.findByDisplayValue("/docs/alpha/a.pdf");
    fireEvent.change(box, { target: { value: "  " } });
    expect(button("Approve").disabled).toBe(true);
    expect(button("Reject").disabled).toBe(false);
    fireEvent.click(button("Approve"));
    expect(calls.filter((c) => c.method === "POST")).toEqual([]);
  });
});

describe("what cannot be taken back lightly", () => {
  const rule = {
    id: "r1",
    name: "Bills",
    priority: 100,
    enabled: true,
    path_prefix: null,
    filename_glob: null,
    ext: ".pdf",
    keyword_any: [],
    target_type: "PROJECT",
    target_id: "x",
    auto_move_folder: null,
    hit_count: 0,
    created_from_feedback: false,
    created_at: "2026-01-01T00:00:00Z",
  };

  it("asks before a rollback in the table and before deleting a rule", async () => {
    const calls = lists({ "GET /api/rules": () => [rule] });
    const ask = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderWithClient(<InboxAuditPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Rollback" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete rule Bills" }));
    expect(ask.mock.calls.map(([question]) => question)).toEqual([
      'Undo "MOVE"? The file goes back to:\n/in/b.pdf',
      'Delete the rule "Bills"? This cannot be undone.',
    ]);
    expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
  });
});

describe("after a Send", () => {
  const consent = { ...move, action_type: "CLOUD_SEND", payload: { filename: "IMG.jpg" } };
  const send = async (off: boolean) => {
    lists({
      "GET /api/proposals?status=PROPOSED": () => [consent],
      [`POST /api/proposals/${consent.id}/decide`]: () => ({ proposal_id: consent.id, result: "APPROVED" }),
    });
    const modules: Modules = { isOn: (key) => !(off && key === "sorting"), ready: true, list: undefined, paused: false };
    renderWithClient(
      <ModulesContext.Provider value={modules}>
        <InboxAuditPage />
      </ModulesContext.Provider>
    );
    fireEvent.click(await screen.findByRole("button", { name: "Send" }));
    return screen.findByText(/Approved\. The picture goes to Claude when sorting runs/);
  };

  it("claims nothing was sent yet", async () => {
    expect((await send(false)).textContent).not.toMatch(/switched off|Sent to/);
  });

  it("says it waits when Sorting is off", async () => {
    expect((await send(true)).textContent).toMatch(/Sorting is switched off, so it waits/);
  });
});

describe("the audit drawer", () => {
  it("opens with nothing from the last time, and offers no rollback on an old list", async () => {
    lists();
    const client = createQueryClient();
    const view = renderWithClient(<AuditDrawer open onClose={() => {}} />, client);
    await screen.findByRole("button", { name: /Rollback/ });
    lists({ "GET /api/audit?limit=200": broken });
    await act(() => client.invalidateQueries({ queryKey: ["inbox"] }));
    await screen.findByText(/Could not refresh the audit trail/);
    expect(button(/Rollback/).disabled).toBe(true);

    const { QueryClientProvider } = await import("@tanstack/react-query");
    const drawer = (open: boolean) => (
      <QueryClientProvider client={client}>
        <AuditDrawer open={open} onClose={() => {}} />
      </QueryClientProvider>
    );
    view.rerender(drawer(false));
    await act(() => new Promise((done) => setTimeout(done, 10)));
    view.rerender(drawer(true));
    expect(screen.queryByRole("button", { name: /Rollback/ })).toBeNull();
    await screen.findByText(/Could not load the audit trail/);
    expect(screen.queryByText("No recorded actions yet.")).toBeNull();
  });
});
