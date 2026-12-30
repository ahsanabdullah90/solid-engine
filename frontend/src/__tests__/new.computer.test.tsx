import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import NewComputerCard from "../components/NewComputerCard";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const status = (over: object = {}) => ({
  empty: true,
  projects: 2,
  categories: 0,
  rules: 1,
  loading: false,
  result: null,
  fetched_copy: false,
  ...over,
});
const made = "2026-12-01T10:00:00Z";

describe("using another computer's backup", () => {
  it("lists, opens with a key typed once, and loads after confirming", async () => {
    const calls = mockFetchRoutes({
      "GET /api/new-computer": () => status(),
      "GET /api/roots": () => [],
      "POST /api/new-computer/place": () => ({
        place: "E:/Backups",
        unreadable: 1,
        backups: [{ folder: "PC-abc123", computer: "PC", copies: [], encrypted: true }],
      }),
      "POST /api/new-computer/open": () => ({ copies: [{ name: "a.dump", made }] }),
      "POST /api/new-computer/load": () => null,
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderWithClient(<NewComputerCard />);

    fireEvent.click(await screen.findByRole("button", { name: "Use a backup from another computer" }));
    expect(await screen.findByText("1 folder could not be read there.")).toBeTruthy();
    const field = screen.getByLabelText("Recovery key for PC") as HTMLInputElement;
    expect(field.type).toBe("password");
    fireEvent.change(field, { target: { value: "made-up" } });
    fireEvent.click(screen.getByRole("button", { name: "Open the encrypted backup" }));

    fireEvent.click(await screen.findByRole("button", { name: "Load this copy" }));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("set aside, not deleted"));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("2 projects, 1 rule."));
    expect(calls.some((c) => c.url.includes("/load"))).toBe(false);

    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Load this copy" }));
    expect(await screen.findByText(/comes back by itself/)).toBeTruthy();
    expect(calls.find((c) => c.url.includes("/load"))?.body).toEqual({ backup: "PC-abc123", copy_name: "a.dump" });
  });

  it("says what to do after loading, and removes the fetched copy only after asking", async () => {
    const calls = mockFetchRoutes({
      "GET /api/new-computer": () =>
        status({ empty: false, fetched_copy: true, result: { state: "loaded", copy_name: "a.dump", message: "" } }),
      "GET /api/roots": () => [{ id: "r1", name: "Scans", root_path: "D:/Scans" }],
      "POST /api/new-computer/remove-copy": () => undefined,
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderWithClient(<NewComputerCard />);

    const find = (await screen.findByRole("button", { name: "Find this folder" })) as HTMLButtonElement;
    expect(find.disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Use a backup from another computer" })).toBeNull();
    const remove = screen.getByRole("button", { name: "Remove the copy fetched from the backup" });
    fireEvent.click(remove);
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("original stays in the backup"));
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    confirm.mockReturnValue(true);
    fireEvent.click(remove);
    await waitFor(() => expect(calls.some((c) => c.url.includes("/remove-copy"))).toBe(true));
  });

  it("keeps a wrong key to correct, then shows plain and encrypted copies once, newest first", async () => {
    let right = false;
    mockFetchRoutes({
      "GET /api/new-computer": () => status(),
      "GET /api/roots": () => [],
      "POST /api/new-computer/place": () => ({
        place: "E:/Backups",
        unreadable: 0,
        backups: [
          { folder: "a", computer: "PC", copies: [{ name: "new.dump", made: "2026-12-03T10:00:00Z" }], encrypted: true },
          { folder: "b", computer: "Laptop", copies: [], encrypted: true },
        ],
      }),
      "POST /api/new-computer/open": (call) => {
        if (!right) return { status: 409, body: { detail: "That key does not open it." } };
        const { backup } = call.body as { backup: string };
        return { copies: backup === "a" ? [{ name: "old.dump", made }, { name: "new.dump", made }] : [] };
      },
    });
    renderWithClient(<NewComputerCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Use a backup from another computer" }));
    const field = (await screen.findByLabelText("Recovery key for PC")) as HTMLInputElement;
    const openButtons = () => screen.getAllByRole("button", { name: "Open the encrypted backup" });

    fireEvent.change(field, { target: { value: "wrong" } });
    fireEvent.click(screen.getAllByLabelText("Show")[0]);
    expect(field.type).toBe("text");
    fireEvent.click(openButtons()[0]);
    expect(await screen.findByText("That key does not open it.")).toBeTruthy();
    expect(field.value).toBe("wrong");

    right = true;
    fireEvent.click(openButtons()[0]);
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Load this copy" })).toHaveLength(2));
    const listed = screen.getAllByText(/^Copy made/).map((row) => row.textContent);
    expect(listed[0]).toContain(new Date("2026-12-03T10:00:00Z").toLocaleString());

    fireEvent.change(screen.getByLabelText("Recovery key for Laptop"), { target: { value: "key" } });
    fireEvent.click(openButtons()[0]);
    expect(await screen.findByText("This backup opens, but holds no copy of the file list.")).toBeTruthy();
  });
});
