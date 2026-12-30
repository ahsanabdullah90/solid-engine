import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import SearchResult from "../components/SearchResult";
import HubPage from "../pages/HubPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const note = "Only its name can be found: this file is a program, not a PDF.";
const file = (read_note: string | null) => ({
  id: "a1",
  filename: "a.pdf",
  full_path: "/in/a.pdf",
  size_bytes: 1,
  status: "INDEXED",
  text_source: null,
  links: [],
  read_note,
});
const hit = (read_note: string | null) => ({
  asset_id: "a1",
  filename: "a.pdf",
  full_path: "/in/a.pdf",
  status: "INDEXED",
  score: 1,
  preview: null,
  passage: [],
  page_number: null,
  heading: null,
  reasons: ["name"],
  read_note,
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("How reading a file went", () => {
  it("is said where the file is listed", async () => {
    mockFetchRoutes({
      "GET /api/modules": () => ({ modules: [] }),
      "GET /api/projects": () => [],
      "GET /api/categories": () => [],
      "GET /api/searches": () => [],
      "GET /api/assets": () => [file(note)],
    });
    renderWithClient(<HubPage />);
    expect(await screen.findByText(note)).toBeTruthy();
  });

  it("is said on a search result, and nothing when all is well", () => {
    renderWithClient(<SearchResult hit={hit(note)} />);
    expect(screen.getByText(note)).toBeTruthy();
    cleanup();
    renderWithClient(<SearchResult hit={hit(null)} />);
    expect(screen.queryByText(/Only its name|Not read in full/)).toBeNull();
  });
});
