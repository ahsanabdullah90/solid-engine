import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, SmartRule } from "../api/client";
import NewRule from "../components/NewRule";
import { renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("needs files to be for, says a move always waits, and sends the rule", async () => {
  vi.spyOn(api, "listProjects").mockResolvedValue([]);
  vi.spyOn(api, "listCategories").mockResolvedValue([{ id: "c1", name: "Bills" }] as never);
  const create = vi.spyOn(api, "createRule").mockResolvedValue({} as SmartRule);
  const saved = vi.fn();
  renderWithClient(<NewRule onSaved={saved} />);

  fireEvent.click(screen.getByRole("button", { name: "New rule" }));
  await screen.findByRole("option", { name: "Category: Bills" });
  fireEvent.change(screen.getByLabelText("Rule name"), { target: { value: "Bills" } });
  fireEvent.change(screen.getByLabelText("They belong to"), { target: { value: "CATEGORY:c1" } });
  const save = screen.getByRole("button", { name: "Save rule" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);

  fireEvent.change(screen.getByLabelText("File type"), { target: { value: ".pdf" } });
  fireEvent.change(screen.getByLabelText("Move them to"), { target: { value: "D:\\Bills" } });
  expect(screen.getByText(/each move waits for your yes/)).toBeTruthy();
  expect(screen.getByText(/out of a private folder/)).toBeTruthy();
  fireEvent.click(save);

  await waitFor(() => expect(saved).toHaveBeenCalled());
  expect(screen.getByRole("status").textContent).toContain("files sorted from now on");
  expect(create).toHaveBeenCalledWith(
    expect.objectContaining({ ext: ".pdf", target_type: "CATEGORY", target_id: "c1", auto_move_folder: "D:\\Bills" }),
  );
});
