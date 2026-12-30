import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import AuditDrawer from "../components/AuditDrawer";
import InboxAuditPage from "../pages/InboxAuditPage";
import { mockFetchRoutes, renderWithClient, type RecordedFetchCall } from "./testUtils";

const entry = (id: string, action_type: string, day: number, more: object = {}) => ({
  id,
  action_type,
  source_path: "/in/b.pdf",
  dest_path: "/docs/b.pdf",
  sha256_before: "x",
  sha256_after: "x",
  details: {},
  reversible: action_type === "MOVE",
  reverted_at: null,
  created_at: `2026-01-0${day}T00:00:00Z`,
  ...more,
});
const send = (day: number) => ({
  id: "s1",
  service: "DeepSeek",
  purpose: "sorting",
  file_names: ["plan.pdf"],
  size_bytes: 10,
  cost_usd: 0.01,
  outcome: "sent",
  created_at: `2026-01-0${day}T00:00:00Z`,
  finished_at: null,
});
const api = (entries: object[], more: Record<string, (call: RecordedFetchCall) => unknown> = {}) =>
  mockFetchRoutes({
    "GET /api/proposals": () => [],
    "GET /api/rules": () => [],
    "GET /api/move-sets/latest": () => null,
    "GET /api/audit": () => entries,
    "GET /api/sent": () => ({ items: [send(2)], total: 1 }),
    ...more,
  });
const drawer = () => renderWithClient(<AuditDrawer open onClose={() => {}} />);

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("History and undo", () => {
  it("lists actions and sends newest first, in plain words, saying what cannot be undone", async () => {
    api([entry("a3", "PERMANENT_PURGE", 3), entry("a1", "MOVE", 1)]);
    drawer();
    await screen.findByText("Sent to DeepSeek");
    const words = screen.getAllByText(/Deleted a quarantined file for good|Sent to DeepSeek|Moved a file/);
    expect(words.map((w) => w.textContent)).toEqual([
      "Deleted a quarantined file for good",
      "Sent to DeepSeek",
      "Moved a file",
    ]);
    expect(screen.getAllByText("cannot be undone")).toHaveLength(2);
    expect(screen.getByText("plan.pdf")).toBeTruthy();
  });

  it("undoes a whole list once, through the list's own route", async () => {
    const set = { details: { move_set: "m1" } };
    const calls = api([entry("a4", "MOVE", 4, set), entry("a3", "MOVE", 3, set)], {
      "POST /api/move-sets/m1/undo": () => ({ status: "UNDOING" }),
      "GET /api/move-sets/m1": () => ({ status: "UNDONE", detail: "2 file(s) went back." }),
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    drawer();
    const buttons = await screen.findAllByRole("button", { name: "Undo the whole list" });
    expect(buttons).toHaveLength(1);
    fireEvent.click(buttons[0]);
    expect(await screen.findByText("2 file(s) went back.", {}, { timeout: 3000 })).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.url)).toEqual(["/api/move-sets/m1/undo"]);
  });

  it.each([
    ["the drawer", () => <AuditDrawer open onClose={() => {}} />],
    ["the Inbox table", () => <InboxAuditPage />],
  ])("offers one button for a file moved and changed, naming both, in %s", async (_name, screenOf) => {
    const place = "/other/c.pdf";
    const calls = api([entry("a1", "MOVE", 1)], {
      "POST /api/audit/a1/rollback": (call) => {
        const body = call.body as { accept_path?: string; accept_sha256?: string[] } | undefined;
        if (!body?.accept_path) return { status: 409, body: { detail: "Moved outside.", current_path: place } };
        if (!body.accept_sha256) return { status: 409, body: { detail: "File changed.", current_sha256: "y" } };
        return entry("a1", "MOVE", 1);
      },
    });
    const ask = vi.spyOn(window, "confirm").mockReturnValue(true);
    renderWithClient(screenOf());
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
    const back = () => screen.getByRole<HTMLButtonElement>("button", { name: "Move it back from there" });
    await screen.findByText("Moved outside.");
    fireEvent.click(back());
    await screen.findByText("File changed.");
    expect(screen.queryByRole("button", { name: "Move the current version back" })).toBeNull();
    await waitFor(() => expect(back().disabled).toBe(false));
    fireEvent.click(back());
    await waitFor(() =>
      expect(calls.filter((c) => c.method === "POST").at(-1)?.body).toEqual({
        accept_sha256: ["y"],
        accept_path: place,
      })
    );
    expect(ask).toHaveBeenLastCalledWith(expect.stringContaining("changed since"));
    expect(ask).toHaveBeenLastCalledWith(expect.stringContaining(place));
  });

  it.each([
    ["the drawer", () => <AuditDrawer open onClose={() => {}} />],
    ["the Inbox table", () => <InboxAuditPage />],
  ])("shows where a file moved outside the app is, before moving it, in %s", async (_name, screenOf) => {
    const refusal = { detail: "This file was moved again outside the app.", current_path: "/other/c.pdf" };
    const calls = api([entry("a1", "MOVE", 1)], {
      "POST /api/audit/a1/rollback": (call) =>
        call.body ? entry("a1", "MOVE", 1) : { status: 409, body: refusal },
    });
    const ask = vi.spyOn(window, "confirm").mockReturnValue(true);
    renderWithClient(screenOf());
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
    const back = await screen.findByRole("button", { name: "Move it back from there" });
    expect(screen.getByText("/other/c.pdf")).toBeTruthy();
    ask.mockReturnValueOnce(false);
    fireEvent.click(back);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
    await waitFor(() => expect((back as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(back);
    await waitFor(() =>
      expect(calls.filter((c) => c.method === "POST").at(-1)?.body).toEqual({ accept_path: "/other/c.pdf" })
    );
    expect(ask).toHaveBeenLastCalledWith(expect.stringContaining("/other/c.pdf"));
  });
});
