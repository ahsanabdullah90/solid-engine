import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, Project } from "../api/client";
import ProjectNaming from "../components/ProjectNaming";
import { renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const project = { id: "p1", name: "House", canonical_folder: null, folder_template: null, name_template: null };

it("shows the server's example, warns that the old name goes, and saves without moving anything", async () => {
  const example = vi.spyOn(api, "namingExample").mockResolvedValue({
    before: "scan.pdf",
    folder: "",
    filename: "2026-03-05 House.pdf",
    keeps_old_name: false,
  });
  const save = vi.spyOn(api, "setProjectNaming").mockResolvedValue(project as unknown as Project);
  const saved = vi.fn();
  renderWithClient(<ProjectNaming projects={[project as unknown as Project]} onSaved={saved} />);

  fireEvent.change(screen.getByRole("combobox"), { target: { value: "p1" } });
  fireEvent.change(screen.getByLabelText("File name"), { target: { value: "{date} {project}" } });

  expect(await screen.findByText("Example: scan.pdf becomes 2026-03-05 House.pdf")).toBeTruthy();
  expect(screen.getByText(/the file's own name is replaced/)).toBeTruthy();
  expect(example).toHaveBeenLastCalledWith({
    folder_template: "",
    name_template: "{date} {project}",
    project_name: "House",
  });

  fireEvent.click(screen.getByRole("button", { name: "Save naming" }));

  await waitFor(() => expect(saved).toHaveBeenCalledWith("Saved. No file was renamed or moved."));
  expect(save).toHaveBeenCalledWith("p1", { folder_template: "", name_template: "{date} {project}" });
});

it("shows no folders in the example of a project that has no main folder", async () => {
  const example = vi.spyOn(api, "namingExample");
  renderWithClient(<ProjectNaming projects={[project as unknown as Project]} onSaved={vi.fn()} />);

  fireEvent.change(screen.getByRole("combobox"), { target: { value: "p1" } });
  fireEvent.change(screen.getByLabelText("Folders inside the project folder"), { target: { value: "{year}" } });

  expect(screen.getByText(/no folders are made/)).toBeTruthy();
  expect(screen.queryByText(/^Example:/)).toBeNull();
  expect(example).not.toHaveBeenCalled();
});

it("says why the saved folder of a project is not used", () => {
  const old = { ...project, folder_problem: "it is not a full folder path" };
  renderWithClient(<ProjectNaming projects={[old as unknown as Project]} onSaved={vi.fn()} />);

  expect(screen.getByText("Files are not moved into the folder of House: it is not a full folder path.")).toBeTruthy();
});
