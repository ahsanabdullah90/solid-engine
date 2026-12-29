import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MoveLine, MoveSet } from "../api/client";
import MoveSetPanel from "../components/MoveSetPanel";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const line = (name: string, more: Partial<MoveLine> = {}): MoveLine => ({
  id: name,
  proposal_id: `p-${name}`,
  source_path: `/demo/${name}.txt`,
  destination: `/demo/filed/${name}.txt`,
  size_bytes: 3,
  target_type: "CATEGORY",
  target_name: "Health",
  target_private: false,
  note: null,
  ticked: false,
  result: null,
  detail: null,
  undo_result: null,
  undo_detail: null,
  ...more,
});

const set = (status: string, lines: MoveLine[], more: Partial<MoveSet> = {}): MoveSet => ({
  id: "s1",
  status,
  detail: null,
  fingerprint: "f1",
  created_at: "2026-01-01T00:00:00Z",
  lines,
  left_out: 0,
  ...more,
});

const moveBox = (name: string) =>
  screen.getByRole("checkbox", { name: `Move /demo/${name}.txt` }) as HTMLInputElement;
const later = { timeout: 3000 };

const panel = (waiting = 3) => {
  const changed = vi.fn();
  renderWithClient(<MoveSetPanel waiting={waiting} disabled={false} onChanged={changed} />);
  return changed;
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("several moves approved at once", () => {
  it("shows each line and moves only what is ticked, then undoes the set", async () => {
    const lines = [
      line("a", { target_private: true }),
      line("b"),
      line("c", { note: "DESTINATION_EXISTS" }),
    ];
    const moved = [
      line("a", { ticked: true, result: "MOVED" }),
      line("b"),
      line("c", { note: "DESTINATION_EXISTS" }),
    ];
    let now = set("RUNNING", lines);
    const calls = mockFetchRoutes({
      "GET /api/move-sets/latest": () => null,
      "POST /api/move-sets": () => set("OPEN", lines, { left_out: 7 }),
      "POST /api/move-sets/s1/decide": () => {
        now = set("DONE", moved);
        return set("RUNNING", lines);
      },
      "GET /api/move-sets/s1": () => now,
      "POST /api/move-sets/s1/undo": () => {
        now = set("UNDONE", [{ ...moved[0], undo_result: "UNDONE" }, moved[1], moved[2]], {
          detail: "1 file(s) went back.",
        });
        return set("UNDOING", moved);
      },
    });
    const changed = panel();

    fireEvent.click(await screen.findByRole("button", { name: "List the waiting moves" }));
    await screen.findByText("private");
    expect(screen.getByText("A file with that name is already there")).toBeTruthy();
    expect(screen.getByText("7 more waiting move(s) are not in this list.")).toBeTruthy();
    expect([moveBox("a").checked, moveBox("b").checked, moveBox("c").checked]).toEqual([true, true, false]);
    expect(moveBox("c").disabled).toBe(true);

    fireEvent.click(moveBox("b"));
    fireEvent.click(screen.getByRole("button", { name: "Move 1 file(s)" }));
    expect(await screen.findByText("Moved", undefined, later)).toBeTruthy();
    expect(calls.find((c) => c.url === "/api/move-sets/s1/decide")?.body).toEqual({
      fingerprint: "f1",
      line_ids: ["a"],
    });
    expect(changed).toHaveBeenCalledTimes(1);

    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    fireEvent.click(screen.getByRole("button", { name: "Undo this set" }));
    expect(calls.some((c) => c.url === "/api/move-sets/s1/undo")).toBe(false);
    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Undo this set" }));
    expect(await screen.findByText("Put back", undefined, later)).toBeTruthy();
    expect(screen.getByText("1 file(s) went back.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Undo this set" })).toBeNull();
    expect(changed).toHaveBeenCalledTimes(2);
  });

  it("loads a new list after nothing was moved and keeps the unchanged ticks", async () => {
    const first = [line("a"), line("b"), line("c")];
    const again = [line("a", { id: "a2" }), line("b", { id: "b2" }), line("c", { id: "c2" })].map(
      (l) => ({ ...l, proposal_id: `p-${l.source_path.slice(6, 7)}` })
    );
    let lists = 0;
    mockFetchRoutes({
      "GET /api/move-sets/latest": () => null,
      "POST /api/move-sets": () => set("OPEN", lists++ ? again : first, { id: lists > 1 ? "s2" : "s1" }),
      "POST /api/move-sets/s1/decide": () =>
        set("REFUSED", [
          line("a", { ticked: true, result: "CHANGED", detail: "FILE_CHANGED" }),
          line("b", { ticked: true }),
          line("c"),
        ], { detail: "Nothing was moved: 1 ticked line(s) changed since the list was shown." }),
    });
    panel();

    fireEvent.click(await screen.findByRole("button", { name: "List the waiting moves" }));
    await screen.findByRole("button", { name: "Move 3 file(s)" });
    fireEvent.click(moveBox("c"));
    fireEvent.click(screen.getByRole("button", { name: "Move 2 file(s)" }));

    expect(await screen.findByText(/Nothing was moved/)).toBeTruthy();
    expect(screen.getByText("/demo/a.txt: The file changed since it was proposed")).toBeTruthy();
    await screen.findByRole("button", { name: "Move 1 file(s)" });
    expect([moveBox("a").checked, moveBox("b").checked, moveBox("c").checked]).toEqual([false, true, false]);
  });

  it("says so when no new list can be loaded after nothing was moved", async () => {
    const lines = [line("a")];
    let lists = 0;
    mockFetchRoutes({
      "GET /api/move-sets/latest": () => null,
      "POST /api/move-sets": () => (lists++ ? { status: 500, body: { detail: "Database is off." } } : set("OPEN", lines)),
      "POST /api/move-sets/s1/decide": () => set("RUNNING", lines),
      "GET /api/move-sets/s1": () =>
        set("REFUSED", [line("a", { ticked: true, result: "CHANGED", detail: "FILE_CHANGED" })], {
          detail: "Nothing was moved.",
        }),
    });
    panel();

    fireEvent.click(await screen.findByRole("button", { name: "List the waiting moves" }));
    fireEvent.click(await screen.findByRole("button", { name: "Move 1 file(s)" }));

    expect(await screen.findByText(/A new list could not be loaded: .*Database is off/, undefined, later)).toBeTruthy();
    expect(screen.queryByText(/This is a new list/)).toBeNull();
    expect(screen.getByRole("button", { name: "List the waiting moves" })).toBeTruthy();
  });

  it("offers the undo again after a reload, with why a file stayed", async () => {
    mockFetchRoutes({
      "GET /api/move-sets/latest": () =>
        set("UNDONE", [
          line("a", { ticked: true, result: "MOVED", undo_result: "LEFT", undo_detail: "It is open." }),
        ]),
    });
    panel(0);

    expect(await screen.findByText("Not put back: It is open.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Undo this set" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "List the waiting moves" })).toBeNull();
  });

  it("is not shown when nothing waits and nothing can be undone", async () => {
    const calls = mockFetchRoutes({
      "GET /api/move-sets/latest": () =>
        set("UNDONE", [line("a", { result: "MOVED", undo_result: "UNDONE" })]),
    });
    panel(0);

    await vi.waitFor(() => expect(calls.length).toBe(1));
    expect(screen.queryByText("Approve several moves at once")).toBeNull();
  });
});
