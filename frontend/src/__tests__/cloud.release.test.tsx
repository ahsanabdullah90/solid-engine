import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type Asset } from "../api/client";
import { CloudRelease } from "../components/CloudRelease";

const asset = (cloud_release: string) =>
  ({ id: "a1", filename: "letter.txt", cloud_release, cloud_release_folder: "Site" }) as unknown as Asset;

describe("releasing one filed intake file", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("asks first, keeping private is the focused answer, and only the second button sends", async () => {
    const allow = vi.spyOn(api, "allowCloudForFile").mockResolvedValue(undefined);
    const done = vi.fn();
    render(<CloudRelease asset={asset("allow")} onDone={done} />);

    fireEvent.click(screen.getByRole("button", { name: "Stop keeping this file private" }));
    expect(screen.getByRole("alertdialog").textContent).toContain("any file in Site");
    expect(document.activeElement?.textContent).toBe("Keep private");
    fireEvent.click(screen.getByRole("button", { name: "Keep private" }));
    expect(allow).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Stop keeping this file private" }));
    fireEvent.click(screen.getByRole("button", { name: "Allow cloud for this file" }));
    await waitFor(() => expect(done).toHaveBeenCalled());
    expect(allow).toHaveBeenCalledWith("a1");
  });

  it("shows why the server refused", async () => {
    vi.spyOn(api, "allowCloudForFile").mockRejectedValue(new Error("It stays private: file looks private."));
    render(<CloudRelease asset={asset("allow")} onDone={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Stop keeping this file private" }));
    fireEvent.click(screen.getByRole("button", { name: "Allow cloud for this file" }));
    expect(await screen.findByText("It stays private: file looks private.")).toBeTruthy();
  });

  it("offers no button on a file that stays private", () => {
    render(<CloudRelease asset={asset("kept")} onDone={() => {}} />);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByText(/came from an intake folder/)).toBeTruthy();
  });
});
