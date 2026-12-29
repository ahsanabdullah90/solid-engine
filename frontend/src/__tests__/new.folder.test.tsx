import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import DashboardPage from "../pages/DashboardPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const folder = (local_only: boolean) => ({
  id: "r1",
  name: "Scans",
  root_path: "/x/scans",
  enabled: true,
  local_only,
  processing_level: "full",
  folder_levels: {},
  ignore_globs: [],
});

describe("a folder's privacy", () => {
  it("asks before allowing cloud AI, and makes private without asking", async () => {
    let privateNow = true;
    const calls = mockFetchRoutes({
      // The page shows no folder until these three have answered too.
      "GET /api/dashboard/summary": () => ({}),
      "GET /api/gpu/status": () => ({ loaded_models: [], vram_total_mb: 0, vram_used_mb: 0 }),
      "GET /api/usage/today": () => ({ today_spend_usd: 0, daily_cap_usd: 1, remaining_usd: 1 }),
      "GET /api/roots": () => [folder(privateNow)],
      "PATCH /api/roots/r1": (call) => {
        privateNow = (call.body as { local_only: boolean }).local_only;
        return folder(privateNow);
      },
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const patches = () => calls.filter((c) => c.method === "PATCH").map((c) => c.body);
    renderWithClient(<DashboardPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    expect(screen.queryByText("Cloud AI allowed")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Allow cloud AI" }));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("names and text of its files may then be sent"));
    expect(patches()).toEqual([]);

    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Allow cloud AI" }));
    expect(await screen.findByText("Cloud AI allowed")).toBeTruthy();

    confirm.mockClear();
    fireEvent.click(await screen.findByRole("button", { name: "Make private" }));
    await waitFor(() => expect(screen.queryByText("Cloud AI allowed")).toBeNull());
    expect(confirm).not.toHaveBeenCalled();
    expect(patches()).toEqual([{ local_only: false }, { local_only: true }]);
  });
});

describe("adding watched folders", () => {
  it("starts every one as local-only, also after the first", async () => {
    const calls = mockFetchRoutes({
      "GET /api/roots": () => [],
      "POST /api/roots": () => ({ id: "r1" }),
      "POST /api/roots/r1/reconcile": () => ({ root_id: "r1" }),
    });
    renderWithClient(<DashboardPage />);
    const box = screen.getByRole<HTMLInputElement>("checkbox", { name: /never sent to cloud AI/ });
    const add = async (name: string) => {
      fireEvent.change(screen.getByPlaceholderText("e.g. Photos"), { target: { value: name } });
      fireEvent.change(screen.getByRole("textbox", { name: "Folder" }), { target: { value: `/x/${name}` } });
      fireEvent.click(screen.getByRole("button", { name: /Add Watched Folder/ }));
      await waitFor(() => expect(screen.getByPlaceholderText<HTMLInputElement>("e.g. Photos").value).toBe(""));
    };
    expect(box.checked).toBe(true);
    await add("one");
    expect(box.checked).toBe(true);
    await add("two");
    const sent = calls.filter((c) => c.method === "POST" && c.url === "/api/roots").map((c) => c.body);
    expect(sent).toMatchObject([{ local_only: true }, { local_only: true }]);
  });
});
