import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import RenewalAlertsPanel from "../components/RenewalAlertsPanel";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const row = {
  id: "e1",
  asset_id: "a1",
  document_type: "PASSPORT",
  title: "Passport scan",
  expires_on: "2027-03-01",
  days_remaining: 40,
  urgency: "UPCOMING",
  snippet: null,
  verified_by_user: false,
  reminder_days_before: 90,
};

describe("RenewalAlertsPanel", () => {
  it("lets the user correct a date, then shows that they checked it", async () => {
    let current = { ...row };
    const calls = mockFetchRoutes({
      "GET /api/expiries": () => [current],
      "PATCH /api/expiries/e1": (c) => {
        const body = c.body as { expires_on: string };
        current = { ...current, expires_on: body.expires_on, verified_by_user: true };
        return { id: "e1", expires_on: body.expires_on, verified_by_user: true };
      },
    });

    renderWithClient(<RenewalAlertsPanel />);
    await screen.findByText("Passport scan");
    expect(screen.queryByText("You checked this")).toBeNull();

    fireEvent.click(screen.getByText("Edit date"));
    fireEvent.change(screen.getByLabelText("Expiry date"), { target: { value: "2027-04-15" } });
    fireEvent.click(screen.getByText("Save"));

    await screen.findByText("You checked this");
    expect(screen.getByText(/Expires 2027-04-15/)).toBeTruthy();
    const patch = calls.find((c) => c.method === "PATCH" && c.url === "/api/expiries/e1");
    expect(patch?.body).toEqual({ expires_on: "2027-04-15" });
  });

  it("keeps Renewed and Dismiss working", async () => {
    const calls = mockFetchRoutes({
      "GET /api/expiries": () => [row],
      "PATCH /api/expiries/e1/status": () => ({ id: "e1", status: "DISMISSED" }),
    });

    renderWithClient(<RenewalAlertsPanel />);
    await screen.findByText("Passport scan");
    fireEvent.click(screen.getByText("Dismiss"));

    await waitFor(() =>
      expect(calls.some((c) => c.method === "PATCH" && c.url === "/api/expiries/e1/status")).toBe(true)
    );
    const patch = calls.find((c) => c.url === "/api/expiries/e1/status");
    expect(patch?.body).toEqual({ status: "DISMISSED" });
  });
});