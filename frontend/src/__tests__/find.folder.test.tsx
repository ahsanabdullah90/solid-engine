import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import FindFolderCard from "../components/FindFolderCard";
import { renderWithClient } from "./testUtils";

const folder = { root_id: "r1", name: "Docs", old_path: "C:\\Made up\\Docs" };
const match = { path: "D:\\Docs", matched: 3, changed: 0, missing: 0, new: 1, checked: 3, checked_same: 3, online: 0, other_marker: false, enough: true };

afterEach(cleanup);

beforeEach(() => {
  vi.restoreAllMocks();
  vi.spyOn(api, "foldersToFind").mockResolvedValue([folder]);
});

async function compare() {
  renderWithClient(<FindFolderCard />);
  fireEvent.change(await screen.findByLabelText("Where Docs is now"), { target: { value: "D:\\Docs" } });
  fireEvent.click(screen.getByRole("button", { name: "Compare" }));
}

describe("finding a folder again", () => {
  it("shows the numbers and sends them back only on the yes", async () => {
    vi.spyOn(api, "lookForFolder").mockResolvedValue(match);
    const take = vi.spyOn(api, "takeUpFolder").mockResolvedValue({ root_id: "r1", new_path: "D:\\Docs", files_updated: 3 });
    await compare();

    expect(await screen.findByText(/3 files match, 0 changed, 0 not there, 1 new/)).toBeTruthy();
    expect(take).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Yes, this is the folder" }));

    await waitFor(() =>
      expect(take).toHaveBeenCalledWith("r1", expect.objectContaining({ path: "D:\\Docs", matched: 3, new: 1 })),
    );
  });

  it("says before the yes that another computer marked the folder", async () => {
    vi.spyOn(api, "lookForFolder").mockResolvedValue({ ...match, other_marker: true, online: 2 });
    await compare();

    expect(await screen.findByText(/it will stop scanning it/)).toBeTruthy();
    expect(screen.getByText(/2 only online, not checked/)).toBeTruthy();
  });

  it("offers no yes for a folder that does not look like it", async () => {
    vi.spyOn(api, "lookForFolder").mockResolvedValue({ ...match, matched: 0, missing: 3, enough: false });
    await compare();

    expect(await screen.findByText(/does not look like the folder/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Yes, this is the folder" })).toBeNull();
  });
});
