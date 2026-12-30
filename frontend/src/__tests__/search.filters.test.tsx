import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import HubPage from "../pages/HubPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const saved = { id: "s1", name: "Old bills", query: "bill", filters: { kind: [".pdf"], max_bytes: 2097152 } };

const routes = (more: Record<string, () => unknown> = {}) =>
  mockFetchRoutes({
    "GET /api/modules": () => ({ modules: [] }),
    "GET /api/projects": () => [{ id: "p1", name: "Alpha" }],
    "GET /api/categories": () => [{ id: "c1", name: "Health" }],
    "GET /api/roots": () => [{ id: "r1", name: "Papers" }],
    "GET /api/assets": () => [],
    "GET /api/workload": () => ({ waiting_to_read: 0 }),
    "GET /api/searches": () => [saved],
    "POST /api/search": () => [],
    ...more,
  });

const words = () => screen.findByPlaceholderText<HTMLInputElement>(/Search across/);
const choose = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const openFilters = async () => {
  fireEvent.click(await screen.findByRole("button", { name: /^Filters/ }));
  await screen.findByRole("option", { name: "Papers" });
};
const search = () => fireEvent.click(screen.getByRole("button", { name: "Search" }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Search filters", () => {
  it("sends each filter that is set, and only those", async () => {
    const calls = routes();
    renderWithClient(<HubPage />);
    fireEvent.change(await words(), { target: { value: "rent" } });
    await openFilters();
    choose("Project", "p1");
    choose("Category", "c1");
    choose("Watched folder", "r1");
    choose("Type of file", "PDF");
    choose("Changed from", "2026-01-01");
    choose("Changed to", "2026-02-01");
    choose("At least (MB)", "1");
    choose("At most (MB)", "2");
    expect(screen.getByRole("button", { name: "Filters (8)" })).toBeTruthy();
    search();
    const sent = () => calls.filter((c) => c.url === "/api/search").at(-1)?.body as Record<string, unknown>;
    await waitFor(() =>
      expect(sent()?.filters).toEqual({
        project_id: "p1",
        category_id: "c1",
        folder_id: "r1",
        kind: [".pdf"],
        changed_from: "2026-01-01",
        changed_to: "2026-02-01",
        min_bytes: 1048576,
        max_bytes: 2097152,
      })
    );
    choose("Type of file", "");
    fireEvent.click(screen.getByRole("button", { name: "Remove filters" }));
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Search" }).disabled).toBe(false));
    search();
    await waitFor(() => expect(sent()?.filters).toEqual({}));
  });

  it("saves the words with the filters, and says why a name is refused", async () => {
    let taken = true;
    const calls = routes({
      "POST /api/searches": () =>
        taken ? { status: 409, body: { detail: "A saved search already has this name." } } : { status: 201, body: saved },
    });
    renderWithClient(<HubPage />);
    fireEvent.change(await words(), { target: { value: "rent" } });
    await openFilters();
    choose("Type of file", "PDF");
    fireEvent.click(screen.getByRole("button", { name: "Save this search" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("A saved search already has this name.")).toBeTruthy();
    taken = false;
    choose("Name of the saved search", "Rent papers");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByLabelText("Name of the saved search")).toBeNull());
    expect(calls.filter((c) => c.method === "POST" && c.url === "/api/searches").at(-1)?.body).toEqual({
      name: "Rent papers",
      query: "rent",
      filters: { kind: [".pdf"] },
    });
  });

  it("runs a saved search and shows what it holds", async () => {
    const calls = routes({ "POST /api/searches/s1/run": () => [] });
    renderWithClient(<HubPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Old bills" }));
    expect(await screen.findByText("No file matches.")).toBeTruthy();
    expect((await words()).value).toBe("bill");
    expect(screen.getByRole("button", { name: "Filters (2)" })).toBeTruthy();
    expect(calls.some((c) => c.url === "/api/searches/s1/run")).toBe(true);
  });

  const stored = {
    id: "s2",
    name: "Gone",
    query: "bill",
    filters: {
      project_id: "removed-p",
      category_id: "removed-c",
      folder_id: "removed-r",
      kind: null,
      changed_from: null,
      changed_to: null,
      min_bytes: null,
      max_bytes: null,
    },
  };

  it("says when a kept search names something that is gone, and can save it again", async () => {
    const calls = routes({
      "GET /api/searches": () => [stored],
      "POST /api/searches/s2/run": () => [],
      "POST /api/searches": () => ({ status: 201, body: stored }),
    });
    renderWithClient(<HubPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Gone" }));
    await screen.findByText("No file matches.");
    fireEvent.click(screen.getByRole("button", { name: "Filters (3)" }));
    expect(await screen.findByRole("option", { name: "A project that is no longer here" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "A category that is no longer here" })).toBeTruthy();
    expect(await screen.findByRole("option", { name: "A folder that is no longer here" })).toBeTruthy();
    expect(screen.getByLabelText<HTMLSelectElement>("Project").value).toBe("removed-p");
    fireEvent.click(screen.getByRole("button", { name: "Save this search" }));
    choose("Name of the saved search", "Gone again");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByLabelText("Name of the saved search")).toBeNull());
    expect(calls.find((c) => c.method === "POST" && c.url === "/api/searches")?.body).toEqual({
      name: "Gone again",
      query: "bill",
      filters: stored.filters,
    });
    choose("Project", "");
    expect(screen.queryByRole("option", { name: "A project that is no longer here" })).toBeNull();
  });

  it("holds the saved searches while a search runs", async () => {
    let answer: (hits: unknown[]) => void = () => {};
    routes({ "POST /api/search": () => new Promise((resolve) => (answer = resolve)) });
    renderWithClient(<HubPage />);
    const kept = await screen.findByRole<HTMLButtonElement>("button", { name: "Old bills" });
    fireEvent.change(await words(), { target: { value: "rent" } });
    search();
    await waitFor(() => expect(kept.disabled).toBe(true));
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Delete saved search Old bills" }).disabled).toBe(true);
    answer([]);
    await waitFor(() => expect(kept.disabled).toBe(false));
  });

  it("deletes a saved search only after asking", async () => {
    const calls = routes({ "DELETE /api/searches/s1": () => ({ removed: true }) });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderWithClient(<HubPage />);
    const button = await screen.findByRole("button", { name: "Delete saved search Old bills" });
    fireEvent.click(button);
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    confirm.mockReturnValue(true);
    fireEvent.click(button);
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE")).toBe(true));
  });
});
