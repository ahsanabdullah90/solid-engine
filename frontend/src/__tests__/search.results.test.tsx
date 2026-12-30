import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import HubPage from "../pages/HubPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const hit = {
  asset_id: "a1",
  filename: "insurance.pdf",
  full_path: "/demo/Car/insurance.pdf",
  status: "INDEXED",
  score: 0.03,
  preview: "Start of the file",
  passage: [
    { text: "The car ", marked: false },
    { text: "insurance", marked: true },
    { text: " ends on 3 May.", marked: false },
  ],
  page_number: 4,
  heading: "Cover",
  reasons: ["words", "name", "meaning"],
};

const routes = (hits: unknown[]) => ({
  "GET /api/modules": () => ({ modules: [] }),
  "GET /api/projects": () => [],
  "GET /api/categories": () => [],
  "GET /api/assets": () => [],
  "GET /api/workload": () => ({ waiting_to_read: 0 }),
  "POST /api/search": () => hits,
});

async function searchFor(text: string) {
  renderWithClient(<HubPage />);
  fireEvent.change(await screen.findByPlaceholderText(/Search across/), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Search results", () => {
  it("show the passage with the words marked, the page and why the file matched", async () => {
    mockFetchRoutes(routes([hit]));
    await searchFor("insurance");
    const marked = await screen.findByText("insurance", { selector: "mark" });
    expect(marked.parentElement?.textContent).toBe("The car insurance ends on 3 May.");
    expect(screen.getByText("Page 4 · Cover")).toBeTruthy();
    for (const reason of ["Words in the text", "File name", "Meaning"]) expect(screen.getByText(reason)).toBeTruthy();
    expect(screen.queryByText("Start of the file")).toBeNull();
    expect(screen.queryByText(/RRF/)).toBeNull();
  });

  it("show the start of the file when there is no passage, and say when nothing matches", async () => {
    mockFetchRoutes(routes([{ ...hit, passage: [], page_number: null, heading: null, reasons: ["name"] }]));
    await searchFor("insurance");
    expect(await screen.findByText("Start of the file")).toBeTruthy();
    cleanup();
    mockFetchRoutes(routes([]));
    await searchFor("zanzibar");
    expect(await screen.findByText("No file matches.")).toBeTruthy();
  });

  it("asks to show a file by its id, and puts a refusal on that result", async () => {
    const asked: string[] = [];
    mockFetchRoutes({
      ...routes([hit]),
      "POST /api/assets/a1/show-in-folder": () => {
        asked.push("a1");
        return { status: 404, body: { detail: "File no longer exists on disk." } };
      },
    });
    await searchFor("insurance");
    fireEvent.click(await screen.findByRole("button", { name: /Show in folder|Open folder/ }));
    expect((await screen.findByRole("alert")).textContent).toBe("File no longer exists on disk.");
    expect(asked).toEqual(["a1"]);
  });
});
