import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import DiagnosticsCard from "../components/DiagnosticsCard";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("DiagnosticsCard", () => {
  it("shows the whole text before it can be saved", async () => {
    vi.spyOn(api, "diagnostics").mockResolvedValue({ text: "Versions\n  App: 2.0.0\n" });
    render(<DiagnosticsCard />);
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Collect diagnostics" }));
    expect((await screen.findByLabelText("Diagnostics text")).textContent).toContain("App: 2.0.0");
    expect(screen.getByRole("button", { name: "Save" })).toBeTruthy();
  });

  it("says when it cannot be collected", async () => {
    vi.spyOn(api, "diagnostics").mockRejectedValue(new Error("The app does not answer."));
    render(<DiagnosticsCard />);
    fireEvent.click(screen.getByRole("button", { name: "Collect diagnostics" }));
    expect((await screen.findByRole("status")).textContent).toContain("does not answer");
  });
});
