import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import SettingsFile from "../components/SettingsFile";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const folder = () => screen.getByLabelText("Folder to write the settings file into");

describe("the settings file card", () => {
  it("says the file is not encrypted before anything is written", () => {
    const write = vi.spyOn(api, "writeSettingsFile");
    render(<SettingsFile />);
    expect(screen.getByText(/This file is not encrypted/)).toBeTruthy();
    expect(write).not.toHaveBeenCalled();
  });

  it("shows where the file went and what was left out", async () => {
    const write = vi.spyOn(api, "writeSettingsFile").mockResolvedValue({
      path: "D:\\Out\\solid-engine-settings-pc.json",
      left_out: [{ name: 'Project "Trip": a keyword', reason: "It looks like a password." }],
    });
    render(<SettingsFile />);
    fireEvent.change(folder(), { target: { value: "D:\\Out" } });
    fireEvent.click(screen.getByRole("button", { name: "Write the file" }));
    expect(await screen.findByText(/a keyword/)).toBeTruthy();
    expect(write).toHaveBeenCalledWith("D:\\Out");
  });

  it("shows why a place is refused", async () => {
    vi.spyOn(api, "writeSettingsFile").mockRejectedValue(new Error("Dropbox uploads that folder."));
    render(<SettingsFile />);
    fireEvent.change(folder(), { target: { value: "D:\\Dropbox" } });
    fireEvent.click(screen.getByRole("button", { name: "Write the file" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Dropbox");
  });
});
