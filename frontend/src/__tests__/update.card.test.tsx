import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import UpdateCard from "../components/UpdateCard";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const status = { available: true, version: "2.0.0", last: null };
const about = {
  old: "2.0.0",
  new: "2.1.0",
  size_mb: 210,
  releases: [{ version: "2.1.0", date: "2027-01-02", lines: ["Search is faster."] }],
  database_changes: true,
};
const FINGERPRINT = "a".repeat(64);

function fill() {
  fireEvent.change(screen.getByLabelText("Update file"), { target: { value: "D:/SolidEngine.nupkg" } });
  fireEvent.change(screen.getByLabelText("Fingerprint"), { target: { value: FINGERPRINT } });
  fireEvent.click(screen.getByText("Look at the file"));
}

describe("UpdateCard", () => {
  it("shows what the update does before it can be started", async () => {
    const calls = mockFetchRoutes({
      "GET /api/system/update": () => status,
      "POST /api/system/update/check": () => about,
      "POST /api/system/update": () => ({ status: "stopping" }),
    });
    renderWithClient(<UpdateCard />);
    await screen.findByText("Update (this is version 2.0.0)");
    expect(screen.queryByText("Update now")).toBeNull();
    fill();
    await screen.findByText("Version 2.0.0 to 2.1.0 (210 MB)");
    screen.getByText("Search is faster.");
    screen.getByText("The database changes.");
    fireEvent.click(screen.getByText("Update now"));
    await screen.findByRole("status");
    expect(calls.at(-1)?.body).toEqual({ path: "D:/SolidEngine.nupkg", sha256: FINGERPRINT });
  });

  it("forgets what it showed when another file is named, and says why one was refused", async () => {
    mockFetchRoutes({
      "GET /api/system/update": () => ({ ...status, last: { ok: false, text: "The update to 2.1.0 did not work." } }),
      "POST /api/system/update/check": () => about,
    });
    renderWithClient(<UpdateCard />);
    await screen.findByText("The update to 2.1.0 did not work.");
    fill();
    await screen.findByText("Update now");
    fireEvent.change(screen.getByLabelText("Update file"), { target: { value: "D:/other.nupkg" } });
    expect(screen.queryByText("Update now")).toBeNull();
  });

  it("stays hidden where the app cannot update itself", async () => {
    mockFetchRoutes({ "GET /api/system/update": () => ({ ...status, available: false }) });
    const { container } = renderWithClient(<UpdateCard />);
    await vi.waitFor(() => expect(container.textContent).toBe(""));
  });
});
