import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import SideBySideDiffModal from "../components/SideBySideDiffModal";
import DuplicatesPage from "../pages/DuplicatesPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const file = (id: string, filename: string) => ({ asset_id: id, filename, full_path: `/d/${filename}`, size_bytes: 1 });
const side = (text: string, notes: string[] = []) => ({ text, notes, complete: notes.length === 0 });
const answer = (over: object = {}) => ({
  left_label: "a",
  right_label: "b",
  added_lines: 0,
  removed_lines: 0,
  lines: [],
  cut: false,
  identical: true,
  left: side("The rent is due."),
  right: side("The rent is due."),
  ...over,
});

function open(left: string, right: string, data = answer()) {
  mockFetchRoutes({ "GET /api/assets/diff": () => data });
  return renderWithClient(<SideBySideDiffModal left={file("l", left)} right={file("r", right)} onClose={() => {}} />);
}

describe("comparing two files", () => {
  it.each([
    ["lease.pdf", "lease.docx"],
    ["lease.docx", "lease.pdf"],
  ])("shows %s and %s each by its own kind", async (left, right) => {
    const { container } = open(left, right);
    await screen.findByText("The rent is due.");
    const frames = container.querySelectorAll("iframe");
    expect([...frames].map((frame) => frame.title)).toEqual(["lease.pdf"]);
    fireEvent.click(screen.getByRole("button", { name: /What is different/ }));
    await screen.findByText("The text of both files is the same.");
  });

  it("shows a picture as a picture beside a PDF", () => {
    const { container } = open("scan.jpg", "scan.pdf");
    expect(container.querySelector("img")?.alt).toBe("scan.jpg");
    expect(container.querySelector("iframe")?.title).toBe("scan.pdf");
  });

  it("never says identical when not all was read", async () => {
    open("a.docx", "b.docx", answer({ identical: false, left: side("x", ["Not read: pictures."]) }));
    await screen.findByText(/may still differ/);
    expect(screen.getByText("Left file: Not read: pictures.")).toBeTruthy();
    expect(screen.queryByText(/is the same\.$/)).toBeNull();
  });

  it("says why there is nothing to show", async () => {
    const none = side("", ["No text was found in this file."]);
    open("a.docx", "b.docx", answer({ identical: false, left: none, right: none }));
    await screen.findByText("There is no text to compare.");
    expect(screen.getByText("Left file: No text was found in this file.")).toBeTruthy();
  });
});

describe("a Word file and its PDF", () => {
  it("is offered to be kept, first, and is not counted as space to win back", async () => {
    const member = (id: string, filename: string) => ({
      asset_id: id,
      full_path: `/d/${filename}`,
      filename,
      size_bytes: 10,
      canonical_score: 1,
    });
    mockFetchRoutes({
      "GET /api/duplicates": () => [
        {
          id: "g",
          match_type: "NEAR_TEXT",
          similarity_score: 0.98,
          canonical_asset_id: "a",
          diff_summary: null,
          reclaimable_bytes: 0,
          pdf_of: "Word",
          members: [member("a", "lease.docx"), member("b", "lease.pdf")],
        },
      ],
      "GET /api/audits/cli/status": () => ({ czkawka_cli: false }),
    });
    renderWithClient(<DuplicatesPage />);
    await screen.findByText("Looks like a PDF of this Word file.");
    expect(screen.getByRole("button", { name: "Keep both" }).className).toContain("order-first");
    expect(screen.queryByText(/Reclaimable/)).toBeNull();
  });
});
