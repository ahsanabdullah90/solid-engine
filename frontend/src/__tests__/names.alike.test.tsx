import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import NamesAlike from "../components/NamesAlike";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const side = (id: string, name: string, files: number) => ({ id, name, path: name, files });
const pair = { kind: "project", a: side("1", "Boat shed", 1), b: side("2", "Boatshed", 4) };

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Names that look alike", () => {
  it("shows each pair and drops one the person says is two things", async () => {
    let pairs = [pair];
    const calls = mockFetchRoutes({
      "GET /api/names/similar": () => ({ pairs, more: 3 }),
      "POST /api/names/similar/different": () => {
        pairs = [];
        return {};
      },
    });
    const { container } = renderWithClient(<NamesAlike group="hub" />);
    expect(await screen.findByText("Boatshed")).toBeTruthy();
    expect(screen.getByText("(1 file)", { exact: false })).toBeTruthy();
    expect(screen.getByText("And 3 more pairs.")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "These are different" }));

    await waitFor(() => expect(container.textContent).toBe(""));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ a: "1", b: "2" });
  });

  it("shows nothing when no names look alike", async () => {
    const calls = mockFetchRoutes({ "GET /api/names/similar": () => ({ pairs: [], more: 0 }) });
    const { container } = renderWithClient(<NamesAlike group="hub" />);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
  });
});
