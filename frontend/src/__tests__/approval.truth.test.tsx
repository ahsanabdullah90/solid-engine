import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import InboxAuditPage from "../pages/InboxAuditPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const move = {
  id: "33333333-3333-3333-3333-333333333333",
  asset_id: "44444444-4444-4444-4444-444444444444",
  action_type: "MOVE",
  payload: { source_path: "/docs/a.pdf", destination_path: "/docs/alpha/a.pdf" },
  reason: null,
  status: "PROPOSED",
  created_at: "2026-12-27T06:00:00Z",
};

async function approve(result: string, proposal: typeof move = move) {
  mockFetchRoutes({
    "GET /api/proposals?status=PROPOSED": () => [proposal],
    "GET /api/proposals?status=FAILED": () => [],
    "GET /api/proposals?status=OUT_OF_DATE": () => [],
    "GET /api/proposals?status=EXPIRED": () => [],
    "GET /api/audit?limit=50": () => [],
    "GET /api/rules": () => [],
    [`POST /api/proposals/${proposal.id}/decide`]: () => ({ proposal_id: proposal.id, result }),
  });
  renderWithClient(<InboxAuditPage />);
  fireEvent.click(await screen.findByRole("button", { name: /^Approve$/i }));
}

describe("The Inbox says what really happened to an approval", () => {
  it.each([
    ["EXECUTED", /approved and executed with SHA-256/i],
    ["OUT_OF_DATE", /Nothing was moved: the file changed or was renamed/i],
    ["DESTINATION_REFUSED", /Nothing was moved: that folder is outside/i],
    ["NAME_TAKEN", /Nothing was moved: a file with that name is already in that folder/i],
    ["NOT_CARRIED_OUT", /Nothing was moved: this approval could not be carried out/i],
    ["PROPOSAL_NOT_FOUND", /Nothing was moved: this approval could not be carried out/i],
  ])("%s", async (result, message) => {
    await approve(result);
    await screen.findByText(message);
    if (result !== "EXECUTED") expect(screen.queryByText(/approved and executed/i)).toBeNull();
  });

  it("does not claim a file was moved when a link was approved", async () => {
    await approve("EXECUTED", { ...move, action_type: "LINK" });
    await screen.findByText("Proposal approved. The file is linked.");
  });

  it("keeps the typed folder after a refusal so it can be corrected", async () => {
    mockFetchRoutes({
      "GET /api/proposals?status=PROPOSED": () => [move],
      "GET /api/proposals?status=FAILED": () => [],
      "GET /api/proposals?status=OUT_OF_DATE": () => [],
      "GET /api/proposals?status=EXPIRED": () => [],
      "GET /api/audit?limit=50": () => [],
      "GET /api/rules": () => [],
      [`POST /api/proposals/${move.id}/decide`]: () => ({ result: "DESTINATION_REFUSED" }),
    });
    renderWithClient(<InboxAuditPage />);
    const input = await screen.findByDisplayValue("/docs/alpha/a.pdf");
    fireEvent.change(input, { target: { value: "/elsewhere/a.pdf" } });
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/i }));
    await screen.findByText(/that folder is outside/i);
    expect(screen.getByDisplayValue("/elsewhere/a.pdf")).toBeTruthy();
  });

  it("says when a bulk approval left some items undone", async () => {
    const link = { ...move, action_type: "LINK" };
    mockFetchRoutes({
      "GET /api/proposals?status=PROPOSED": () => [link],
      "GET /api/proposals?status=FAILED": () => [],
      "GET /api/proposals?status=OUT_OF_DATE": () => [],
      "GET /api/proposals?status=EXPIRED": () => [],
      "GET /api/audit?limit=50": () => [],
      "GET /api/rules": () => [],
      "POST /api/proposals/decide-batch": () => ({
        decided: 0,
        proposal_ids: [],
        skipped: [{ proposal_id: link.id, reason: "could not be carried out" }],
      }),
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderWithClient(<InboxAuditPage />);
    await screen.findByRole("button", { name: /^Approve$/i }); // the list is loaded
    fireEvent.click(screen.getByRole("button", { name: "Approve all links" }));
    await screen.findByText(/Approved 0 link\(s\).*1 could not be approved/);
  });
});
