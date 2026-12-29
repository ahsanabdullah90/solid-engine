import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import RelocationCard from "../components/RelocationCard";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("RelocationCard", () => {
  it("offers the found place and only moves the folder when clicked", async () => {
    const id = "33333333-3333-3333-3333-333333333333";
    const calls = mockFetchRoutes({
      "GET /api/roots/relocations": () => [
        { root_id: id, name: "Photos", old_path: "D:\\Photos", candidates: ["E:\\Photos"] },
      ],
      [`POST /api/roots/${id}/relocate`]: () => ({ new_path: "E:\\Photos", files_updated: 3 }),
    });

    renderWithClient(<RelocationCard />);
    expect(await screen.findByText("Update to E:\\Photos")).toBeTruthy();
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    fireEvent.click(screen.getByText("Update to E:\\Photos"));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ new_path: "E:\\Photos" });
  });
});
