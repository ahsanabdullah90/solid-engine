import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import SettingsFileRead from "../components/SettingsFileRead";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const line = (id: string, title: string, needs: string[] = [], warning: string | null = null) => ({
  id,
  section: "Lines",
  title,
  warning,
  needs,
  details: id === "p" ? [{ what: "description", yours: "mine", theirs: "from there" }] : [],
});

const choose = () => {
  const file = new File(['{"solid_engine_settings":1}'], "s.json");
  Object.defineProperty(file, "text", { value: () => Promise.resolve('{"solid_engine_settings":1}') });
  fireEvent.change(screen.getByLabelText(/Read a settings file/), { target: { files: [file] } });
};

const box = (name: string) => screen.getByRole("checkbox", { name }) as HTMLInputElement;

describe("reading a settings file", () => {
  it("ticks nothing beforehand, and takes only what is ticked", async () => {
    vi.spyOn(api, "previewSettingsFile").mockResolvedValue({
      token: "t",
      changes: [line("p", "Add Trip"), line("r", "Add rule visas", ["p"]), line("x", "ignore *", [], "Files here will no longer be read or backed up.")],
      notes: [{ name: "Health", reason: "Yours stays." }],
    });
    const take = vi.spyOn(api, "takeFromSettingsFile").mockResolvedValue({ taken: 2 });
    render(<SettingsFileRead />);
    choose();
    await screen.findByText("Add Trip");
    expect(screen.getAllByRole("checkbox").every((c) => !(c as HTMLInputElement).checked)).toBe(true);
    expect(screen.getByText(/no longer be read or backed up/)).toBeTruthy();
    expect(screen.getByText(/Yours stays/)).toBeTruthy();
    expect(screen.getByText(/description:/).textContent).toContain("mine");
    expect(screen.getByText(/description:/).textContent).toContain("from there");

    fireEvent.click(box("Add rule visas"));
    expect(box("Add Trip").checked).toBe(true);
    fireEvent.click(box("Add Trip"));
    expect(box("Add rule visas").checked).toBe(false);
    fireEvent.click(box("Add rule visas"));
    fireEvent.click(screen.getByRole("button", { name: "Take the ticked (2)" }));
    await waitFor(() => expect(take).toHaveBeenCalledWith('{"solid_engine_settings":1}', "t", expect.arrayContaining(["p", "r"])));
    expect(await screen.findByText("Taken: 2.")).toBeTruthy();
  });
});
