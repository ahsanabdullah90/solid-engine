import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import RulesFile from "../components/RulesFile";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const report = (added: boolean) => ({
  names: ["bills"],
  skipped: [{ name: "old", reason: 'There is no project called "Gone".' }],
  added,
});
const api = () =>
  mockFetchRoutes({
    "GET /api/rules/export": () => ({
      file: { solid_engine_rules: 1, rules: [] },
      left_out: [{ name: "far", reason: "Its folder is not inside a watched folder." }],
    }),
    "POST /api/rules/import": (call) => report((call.body as { add: boolean }).add),
  });
const pick = () => {
  const file = new File(["{}"], "rules.json");
  file.text = async () => "{}";
  fireEvent.change(screen.getByLabelText("Rules file"), { target: { files: [file] } });
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Rules as a file", () => {
  it("shows what a file would add and what it leaves out, and adds only when told", async () => {
    const calls = api();
    const added = vi.fn();
    renderWithClient(<RulesFile onAdded={added} />);
    pick();
    expect(await screen.findByText("bills")).toBeTruthy();
    expect(screen.getByText(/There is no project called "Gone"/)).toBeTruthy();
    expect(calls.map((c) => c.body)).toEqual([{ content: "{}", add: false }]);
    expect(added).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Add 1 rule(s)" }));

    expect(await screen.findByText("Added 1 rule(s), all switched off.")).toBeTruthy();
    expect(calls.at(-1)?.body).toEqual({ content: "{}", add: true });
    expect(added).toHaveBeenCalled();
  });

  it("adds nothing on cancel", async () => {
    const calls = api();
    renderWithClient(<RulesFile onAdded={() => {}} />);
    pick();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(screen.queryByText("bills")).toBeNull();
    expect(calls).toHaveLength(1);
  });

  it("saves the rules and names the ones the file cannot hold", async () => {
    api();
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderWithClient(<RulesFile onAdded={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Save rules to a file" }));
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(await screen.findByText(/far: Its folder is not inside a watched folder/)).toBeTruthy();
  });
});
