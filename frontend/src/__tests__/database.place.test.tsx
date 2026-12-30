import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import DatabasePlaceCard from "../components/DatabasePlaceCard";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const base = {
  data_folder: "C:/app/.solid_runtime",
  cloud_synced_by: [],
  own_folder: null,
  move_command: "python backend/scripts/local_services.py move-data <folder>",
};

describe("DatabasePlaceCard", () => {
  it("warns when the database is inside the app folder", async () => {
    mockFetchRoutes({ "GET /api/system/database-place": () => ({ ...base, inside_app_folder: true }) });
    renderWithClient(<DatabasePlaceCard />);
    await screen.findByText("Move your database out of the app folder");
  });

  it("warns when the database is in a folder of your own, and names the move", async () => {
    mockFetchRoutes({
      "GET /api/system/database-place": () => ({ ...base, inside_app_folder: false, own_folder: "Desktop" }),
    });
    renderWithClient(<DatabasePlaceCard />);
    await screen.findByText("Your database is in your Desktop folder");
    expect(screen.getByText(/then the app cannot start/)).toBeTruthy();
    expect(screen.getByText(/move-data/)).toBeTruthy();
  });

  it("stays hidden when the database is outside the app and not synced", async () => {
    mockFetchRoutes({
      "GET /api/system/database-place": () => ({ ...base, inside_app_folder: false }),
    });
    const { container } = renderWithClient(<DatabasePlaceCard />);
    await vi.waitFor(() => expect(container.textContent).toBe(""));
  });
});
