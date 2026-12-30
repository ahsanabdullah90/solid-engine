import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("The search box at the top", () => {
  it("runs the Hub's own search and shows its results, also for a word only inside a file", async () => {
    const calls = mockFetchRoutes({
      "POST /api/search": () => [
        {
          asset_id: "a1",
          filename: "letter.pdf",
          full_path: "/in/letter.pdf",
          status: "INDEXED",
          score: 1,
          preview: null,
          passage: [{ text: "the " }, { text: "boiler", marked: true }],
          page_number: 2,
          heading: null,
          reasons: ["words"],
          read_note: null,
        },
      ],
    });
    renderWithClient(<App />);
    const box = await screen.findByPlaceholderText("Quick search assets...");
    fireEvent.change(box, { target: { value: "boiler" } });
    fireEvent.submit(box.closest("form")!);

    expect(await screen.findByText("boiler", { selector: "mark" })).toBeTruthy();
    expect(screen.getByPlaceholderText<HTMLInputElement>(/Search across/).value).toBe("boiler");
    const sent = calls.filter((c) => c.url === "/api/search").map((c) => c.body);
    expect(sent).toEqual([{ query: "boiler", use_semantic: true, limit: 25, filters: {} }]);

    fireEvent.submit(box.closest("form")!);
    await waitFor(() => expect(calls.filter((c) => c.url === "/api/search")).toHaveLength(2));
  });
});
