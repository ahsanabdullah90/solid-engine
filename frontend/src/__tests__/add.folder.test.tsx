import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { describeSchedule } from "../pages/BackupsPage";
import DashboardPage from "../pages/DashboardPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const answered = {
  "GET /api/dashboard/summary": () => ({}),
  "GET /api/gpu/status": () => ({ loaded_models: [], vram_total_mb: 0, vram_used_mb: 0 }),
  "GET /api/usage/today": () => ({ today_spend_usd: 0, daily_cap_usd: 1, remaining_usd: 1 }),
};

const folder = {
  id: "r1",
  name: "Scans",
  root_path: "D:\\Scans",
  enabled: true,
  local_only: true,
  processing_level: "full",
  folder_levels: {},
  ignore_globs: [],
};

const pathBox = () => screen.getByRole<HTMLInputElement>("textbox", { name: "Folder" });

describe("adding a folder", () => {
  it("offers the first folder while there is none, and takes a picked or pasted path", async () => {
    mockFetchRoutes({
      ...answered,
      "GET /api/roots": () => [],
      "POST /api/folders/pick": () => ({ path: "E:\\Photos" }),
    });
    renderWithClient(<DashboardPage />);

    fireEvent.click(await screen.findByRole("button", { name: "Add a folder" }));
    expect(document.activeElement).toBe(screen.getByPlaceholderText("e.g. Photos"));
    expect(screen.getByRole<HTMLInputElement>("checkbox", { name: /never sent to cloud AI/ }).checked).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /Browse/ }));
    await waitFor(() => expect(pathBox().value).toBe("E:\\Photos"));

    fireEvent.change(pathBox(), { target: { value: ' "D:\\My Files" ' } });
    expect(pathBox().value).toBe("D:\\My Files");
  });

  it("shows how many files are found, read and waiting", async () => {
    mockFetchRoutes({
      ...answered,
      "GET /api/roots": () => [folder],
      "GET /api/roots/file-counts": () => ({ r1: { found: 12, read: 5, waiting: 7 } }),
    });
    renderWithClient(<DashboardPage />);

    expect(await screen.findByText("12 files found · 5 read · 7 waiting")).toBeTruthy();
    expect(screen.queryByText("Add your first folder")).toBeNull();
  });
});

describe("a backup schedule's time", () => {
  it("is shown in this computer's time, not UTC", () => {
    const schedule = { cadence: "DAILY", hour: 4, minute: 30, weekday: 6 };
    const local = new Date();
    local.setUTCHours(4, 30, 0, 0);
    const two = (n: number) => String(n).padStart(2, "0");

    expect(describeSchedule(schedule as never)).toBe(`Daily at ${two(local.getHours())}:${two(local.getMinutes())}`);
  });
});
