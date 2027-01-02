import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import PersonalVaultPanel from "../components/PersonalVaultPanel";
import DuplicatesPage from "../pages/DuplicatesPage";
import type { DuplicateGroup } from "../api/client";
import InboxAuditPage from "../pages/InboxAuditPage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("InboxAuditPage workflows", () => {
  it("approves with edited override destination, rejects, simulates rules, and rolls back audit", async () => {
    const proposals = [
      {
        id: "prop-1",
        asset_id: "asset-1",
        action_type: "MOVE",
        payload: {
          source_path: "/inbox/contract.pdf",
          destination_path: "/projects/alpha/contract.pdf",
        },
        reason: "Matched project Alpha",
        status: "PROPOSED",
        created_at: "2026-12-12T10:00:00Z",
      },
      {
        id: "prop-2",
        asset_id: "asset-2",
        action_type: "MOVE",
        payload: {
          source_path: "/inbox/notes.txt",
          destination_path: "/projects/beta/notes.txt",
        },
        reason: "Low confidence",
        status: "PROPOSED",
        created_at: "2026-12-12T10:01:00Z",
      },
    ];
    const auditLogs = [
      {
        id: "audit-1",
        action_type: "QUARANTINE",
        source_path: "/docs/dup.pdf",
        dest_path: "/docs/.solid_quarantine/2026-12-12/dup.pdf",
        sha256_before: "abc123",
        sha256_after: "abc123",
        reversible: true,
        reverted_at: null,
        created_at: "2026-12-12T09:00:00Z",
      },
    ];

    const calls = mockFetchRoutes({
      "GET /api/proposals": () => proposals,
      "GET /api/audit": () => auditLogs,
      "GET /api/rules": () => [],
      "POST /api/proposals/prop-1/decide": () => ({ result: "EXECUTED" }),
      "POST /api/proposals/prop-2/decide": () => ({ result: "REJECTED" }),
      "POST /api/rules/simulate": () => ({
        dry_run: true,
        evaluated_assets: 12,
        matched_count: 1,
        conflict_policy: "skip",
        matches: [
          {
            asset_id: "asset-9",
            filename: "invoice.pdf",
            source_path: "/inbox/invoice.pdf",
            rule_id: "rule-1",
            rule_name: "Invoices -> Finance",
            target_type: "CATEGORY",
            target_id: "cat-1",
            proposed_move_destination: "/finance/invoice.pdf",
            resolved_destination: "/finance/invoice.pdf",
            has_conflict: false,
            conflict_resolution: "move",
          },
        ],
      }),
      "POST /api/audit/audit-1/rollback": () => ({
        ...auditLogs[0],
        reverted_at: "2026-12-12T10:05:00Z",
      }),
    });

    renderWithClient(<InboxAuditPage />);

    const destInputs = await screen.findAllByDisplayValue("/projects/alpha/contract.pdf");
    fireEvent.change(destInputs[0], { target: { value: "/projects/alpha/legal/contract.pdf" } });

    const approveButtons = screen.getAllByRole("button", { name: /^Approve$/i });
    fireEvent.click(approveButtons[0]);

    await screen.findByText("Proposal approved and executed with SHA-256 verification.");
    const approveCall = calls.find((c) => c.url === "/api/proposals/prop-1/decide");
    expect(approveCall?.body).toEqual({
      approved: true,
      override_destination: "/projects/alpha/legal/contract.pdf",
    });

    const rejectButtons = screen.getAllByRole("button", { name: /^Reject$/i });
    fireEvent.click(rejectButtons[1]);

    await screen.findByText("Proposal rejected.");
    const rejectCall = calls.find((c) => c.url === "/api/proposals/prop-2/decide");
    expect(rejectCall?.body).toEqual({ approved: false });

    const policySelect = screen.getByDisplayValue("Conflict: Rename New");
    fireEvent.change(policySelect, { target: { value: "skip" } });
    fireEvent.click(screen.getByRole("button", { name: /Try the rules/i }));

    await screen.findByText(/TRIAL RESULT: 1 \/ 12 matched \(policy: skip\)/);
    const simCall = calls.find((c) => c.url === "/api/rules/simulate");
    expect(simCall?.body).toEqual({ conflict_policy: "skip", limit: 200 });

    vi.spyOn(window, "confirm").mockReturnValue(true); // a rollback asks first
    fireEvent.click(screen.getByRole("button", { name: /^Undo$/ }));
    await screen.findByText("File restored to its original location.");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/audit/audit-1/rollback")).toBe(true);
  });
});

describe("InboxAuditPage batch approval", () => {
  it("approves only LINK proposals with 'Approve all links'", async () => {
    const mk = (id: string, action_type: string) => ({
      id,
      asset_id: `a-${id}`,
      action_type,
      payload: {
        source_path: `/inbox/${id}.pdf`,
        target_name: "Alpha",
        confidence: 0.92,
        ...(action_type === "MOVE" ? { destination_path: `/alpha/${id}.pdf` } : {}),
      },
      reason: null,
      status: "PROPOSED",
      created_at: "2026-12-12T10:00:00Z",
    });
    const calls = mockFetchRoutes({
      "GET /api/proposals": () => [mk("l1", "LINK"), mk("m1", "MOVE"), mk("l2", "LINK")],
      "GET /api/audit": () => [],
      "GET /api/rules": () => [],
      "POST /api/proposals/decide-batch": () => ({ decided: 2, proposal_ids: ["l1", "l2"], skipped: [] }),
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);

    renderWithClient(<InboxAuditPage />);

    await screen.findByText("Waiting for your approval (3)");
    expect(screen.getAllByText(/Link to Alpha \(92%\)/).length).toBe(3);
    fireEvent.click(screen.getByRole("button", { name: "Approve all links" }));

    await screen.findByText("Approved 2 link(s). Moves are approved one by one.");
    const batch = calls.find((c) => c.url === "/api/proposals/decide-batch");
    expect(batch?.body).toEqual({ proposal_ids: ["l1", "l2"], approved: true });
  });
});

describe("InboxAuditPage suggested rules", () => {
  it("shows a suggested rule with its words and switches it on", async () => {
    const rule = {
      id: "rule-7",
      name: "Downloads: .pdf named with 'invoice'",
      priority: 80,
      enabled: false,
      path_prefix: "/downloads",
      filename_glob: null,
      ext: ".pdf",
      keyword_any: ["invoice"],
      target_type: "PROJECT",
      target_id: "proj-1",
      auto_move_folder: null,
      hit_count: 0,
      created_from_feedback: true,
      created_at: "2026-12-12T10:00:00Z",
    };
    const calls = mockFetchRoutes({
      "GET /api/proposals": () => [],
      "GET /api/audit": () => [],
      "GET /api/rules": () => [rule],
      "PATCH /api/rules/rule-7/toggle": () => ({ ...rule, enabled: true }),
    });

    renderWithClient(<InboxAuditPage />);
    await screen.findByText("Suggested");
    expect(screen.getByText(/name has "invoice"/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Switch on" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PATCH" && c.url === "/api/rules/rule-7/toggle")).toBe(true);
    });
  });
});

describe("DuplicatesPage workflows", () => {
  it("resolves selected canonical, ignores group, and shows the comparison method under the summary", async () => {
    const groups: DuplicateGroup[] = [
      {
        id: "grp-1",
        match_type: "NEAR_TEXT",
        similarity_score: 0.96,
        canonical_asset_id: "asset-a",
        diff_summary: null,
        reclaimable_bytes: 2048,
        members: [
          {
            asset_id: "asset-a",
            full_path: "/docs/draft.md",
            filename: "draft.md",
            size_bytes: 2048,
            canonical_score: 70,
            gone: false,
          },
          {
            asset_id: "asset-b",
            full_path: "/docs/final.md",
            filename: "final.md",
            size_bytes: 2048,
            canonical_score: 90,
            gone: false,
          },
        ],
      },
    ];

    const calls = mockFetchRoutes({
      "GET /api/duplicates": () => groups,
      "GET /api/audits/cli/status": () => ({ czkawka_cli: false }),
      "POST /api/duplicates/grp-1/resolve": () => ({ status: "RESOLVED", audit_ids: ["log-1"] }),
      "POST /api/duplicates/grp-1/ignore": () => ({ group_id: "grp-1", status: "IGNORED" }),
      "POST /api/duplicates/grp-1/diff": () => {
        groups[0].diff_summary = "The budget line changed from 450 to 500.";
        return {
          group_id: "grp-1",
          method: "plain",
          private: false,
          analysis: { diff_summary: "The budget line changed from 450 to 500.", recommended_keep: "final.md" },
        };
      },
    });

    renderWithClient(<DuplicatesPage />);
    await screen.findByText("final.md");

    const radios = screen.getAllByRole("radio");
    fireEvent.click(radios[1]);
    fireEvent.click(screen.getByRole("button", { name: /Keep the chosen one/i }));

    await screen.findByText(/1 file is in Quarantine/);
    const resolveCall = calls.find((c) => c.url === "/api/duplicates/grp-1/resolve");
    expect(resolveCall?.body).toEqual({ canonical_asset_id: "asset-b", shown_asset_ids: ["asset-a", "asset-b"] });

    fireEvent.click(screen.getByRole("button", { name: /Keep all/i }));
    await screen.findByText("All of them are kept. Nothing was moved.");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/duplicates/grp-1/ignore")).toBe(true);

    // No system report is mocked, so no AI is assumed: the button offers a plain summary.
    expect(screen.queryByRole("button", { name: /Ask Claude to Diff/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Summarise differences/i }));
    await screen.findByText(/The budget line changed from 450 to 500\./);
    await screen.findByText(/Plain comparison, no AI/);
    expect(screen.getByText(/Private files are compared on this computer only/)).toBeTruthy();
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/duplicates/grp-1/diff")).toBe(true);
  });
});

describe("DuplicatesPage refusals", () => {
  it("shows why nothing was moved, in plain words", async () => {
    const reason = "'final.md' is no longer the same as 'draft.md', so nothing was moved.";
    const member = (id: string, filename: string) => ({
      asset_id: id,
      full_path: `/docs/${filename}`,
      filename,
      size_bytes: 10,
      canonical_score: 50,
      gone: false,
    });
    mockFetchRoutes({
      "GET /api/duplicates": () => [
        {
          id: "grp-1",
          match_type: "EXACT",
          similarity_score: 1,
          canonical_asset_id: "asset-a",
          diff_summary: null,
          reclaimable_bytes: 10,
          members: [member("asset-a", "draft.md"), member("asset-b", "final.md")],
        },
      ],
      "GET /api/audits/cli/status": () => ({ czkawka_cli: false }),
      "POST /api/duplicates/grp-1/resolve": () => ({ status: 409, body: { detail: reason } }),
    });

    renderWithClient(<DuplicatesPage />);
    await screen.findByText("final.md");
    fireEvent.click(screen.getByRole("button", { name: /Keep the chosen one/i }));

    await screen.findByText(reason);
  });
});

describe("PersonalVaultPanel workflows", () => {
  it("unlocks vault, seals candidate, verifies, and restores sealed item", async () => {
    let unlocked = false;
    const sealedItems = [
      {
        id: "vault-1",
        asset_id: "asset-10",
        original_filename: "passport.pdf",
        original_path: "/personal/passport.pdf",
        vault_path: "/personal/.solid_vault/vault-1.enc",
        quarantined_original_path: "/personal/.solid_quarantine/passport.pdf",
        original_size_bytes: 4096,
        encrypted_size_bytes: 4128,
        plaintext_sha256: "deadbeef",
        backend: "AES_256_GCM",
        status: "SEALED",
        sealed_at: "2026-12-12T08:00:00Z",
        last_verified_at: null,
      },
    ];
    const candidates = [
      {
        asset_id: "asset-20",
        filename: "tax_2025.pdf",
        abs_path: "/personal/tax_2025.pdf",
        size_bytes: 8192,
        mime_type: "application/pdf",
        root_label: "Personal",
        local_only: true,
      },
    ];

    const calls = mockFetchRoutes({
      "GET /api/vault/status": () => ({
        unlocked,
        seconds_remaining: unlocked ? 900 : 0,
        age_cli_available: false,
        default_backend: "AES_256_GCM",
        sealed_count: sealedItems.length,
        protected_bytes: 4096,
      }),
      "GET /api/vault/items": () => sealedItems,
      "GET /api/vault/candidates": () => candidates,
      "GET /api/vault/readable-originals": () => ({ hold_days: 7, items: [] }),
      "POST /api/vault/unlock": () => {
        unlocked = true;
        return { unlocked: true };
      },
      "POST /api/vault/seal": () => ({ id: "vault-2" }),
      "GET /api/vault/verify/vault-1": () => ({ verified: true }),
      "POST /api/vault/unseal/vault-1": () => ({ restored_path: "/personal/passport.pdf" }),
    });

    renderWithClient(<PersonalVaultPanel />);
    await screen.findByText("Locked");
    expect(screen.queryByText(/shred/i)).toBeNull(); // shredding was removed from the vault

    const passInput = screen.getByPlaceholderText("Enter vault passphrase (min 8 chars)");
    const unlockBtn = screen.getByRole("button", { name: "Unlock Vault" }) as HTMLButtonElement;
    expect(unlockBtn.disabled).toBe(true);

    fireEvent.change(passInput, { target: { value: "short" } });
    expect(unlockBtn.disabled).toBe(true);

    fireEvent.change(passInput, { target: { value: "correct-horse-battery" } });
    expect(unlockBtn.disabled).toBe(false);
    fireEvent.click(unlockBtn);

    await screen.findByText("Lock Now");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/vault/unlock")).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /Sensitive Candidates/i }));
    const sealBtn = await screen.findByRole("button", { name: "Seal to Vault" });
    fireEvent.click(sealBtn);

    await screen.findByText("File encrypted into .solid_vault/ and original safely quarantined.");
    const sealCall = calls.find((c) => c.url === "/api/vault/seal");
    expect(sealCall?.body).toEqual({
      asset_id: "asset-20",
      backend: "AES_256_GCM",
      quarantine_original: true,
    });

    fireEvent.click(screen.getByRole("button", { name: /Sealed Vault/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Verify" }));
    await screen.findByText("Ciphertext SHA-256 verified intact on disk.");

    fireEvent.click(screen.getByRole("button", { name: "Restore" }));
    await screen.findByText("Checked and restored to: /personal/passport.pdf");
    await waitFor(() => {
      expect(calls.some((c) => c.method === "POST" && c.url === "/api/vault/unseal/vault-1")).toBe(true);
    });
  });
});

describe("DuplicatesPage and the other screens", () => {
  it("has them ask again after copies are set aside, also when the request is refused", async () => {
    let answer: object = { status: "RESOLVED", audit_ids: [] };
    const member = (id: string) => ({ asset_id: id, filename: `${id}.txt`, full_path: `/d/${id}.txt`, size_bytes: 1 });
    mockFetchRoutes({
      "GET /api/modules": () => ({ modules: [] }),
      "GET /api/duplicates": () => [
        {
          id: "grp-1",
          match_type: "EXACT",
          similarity_score: 1,
          reclaimable_bytes: 1,
          canonical_asset_id: "a",
          members: [member("a"), member("b")],
        },
      ],
      "POST /api/duplicates/grp-1/resolve": () => answer,
    });
    const { client } = renderWithClient(<DuplicatesPage />);
    const others = [["inbox", "audit", 50], ["hub", "files"], ["quarantine", "queue"]];
    const stale = () => others.every((key) => client.getQueryState(key)?.isInvalidated);
    const press = async () => {
      for (const key of others) client.setQueryData(key, []);
      const button = await screen.findByRole("button", { name: "Keep the chosen one, put the others in Quarantine" });
      await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
      fireEvent.click(button);
      await waitFor(() => expect(stale()).toBe(true));
    };

    await press();
    answer = { status: 409, body: { detail: "A file changed." } };
    await press();
  });
});

describe("DuplicatesPage while the list loads again", () => {
  const member = (id: string) => ({
    asset_id: id,
    full_path: `/docs/${id}.md`,
    filename: `${id}.md`,
    size_bytes: 10,
    canonical_score: 50,
    gone: false,
  });
  const group = (id: string): DuplicateGroup => ({
    id,
    match_type: "EXACT",
    similarity_score: 1,
    canonical_asset_id: `${id}-a`,
    diff_summary: null,
    reclaimable_bytes: 10,
    members: [member(`${id}-a`), member(`${id}-b`)],
  });
  const chosen = () =>
    screen.getAllByRole("radio").map((r) => (r as HTMLInputElement).checked);

  it("keeps the chosen copy and each group's place when a new group is found", async () => {
    let groups = [group("old")];
    mockFetchRoutes({
      "GET /api/duplicates": () => groups,
      "GET /api/audits/cli/status": () => ({ czkawka_cli: false }),
    });
    const { client } = renderWithClient(<DuplicatesPage />);
    await screen.findByText("old-a.md");
    fireEvent.click(screen.getAllByRole("radio")[1]);

    groups = [group("new"), { ...group("old"), canonical_asset_id: "old-a" }]; // newest first, as served
    await client.invalidateQueries({ queryKey: ["duplicates"] });
    await screen.findByText("new-a.md");

    expect(screen.getAllByText(/-[ab]\.md$/, { selector: "div.font-medium" }).map((e) => e.textContent)).toEqual([
      "old-a.md",
      "old-b.md",
      "new-a.md",
      "new-b.md",
    ]);
    expect(chosen()).toEqual([false, true, true, false]);
  });

  it("locks a group's buttons until the list is loaded again, and keeps the list if that fails", async () => {
    let answer: (value: unknown) => void = () => undefined;
    let asked = 0;
    mockFetchRoutes({
      "GET /api/duplicates": () => {
        asked += 1;
        return asked === 1 ? [group("one")] : new Promise((resolve) => (answer = resolve));
      },
      "GET /api/audits/cli/status": () => ({ czkawka_cli: false }),
      "POST /api/duplicates/one/ignore": () => ({ group_id: "one", status: "IGNORED" }),
    });
    renderWithClient(<DuplicatesPage />);
    const ignore = (await screen.findByRole("button", { name: /Keep all/i })) as HTMLButtonElement;

    fireEvent.click(ignore);
    await screen.findByText("All of them are kept. Nothing was moved.");
    await waitFor(() => expect(asked).toBe(2));
    expect(ignore.disabled).toBe(true);

    answer({ status: 503, body: { detail: "The app is not running." } });
    await waitFor(() => expect(ignore.disabled).toBe(false));
    expect(screen.getByRole("alert").textContent).toContain("What you see may be old.");
    expect(screen.getByText("All of them are kept. Nothing was moved.")).toBeTruthy();
  });

  it("does not show the list from an earlier visit, also after an action", async () => {
    let asked = 0;
    mockFetchRoutes({
      "GET /api/duplicates": () => {
        asked += 1;
        return asked < 3 ? [group("earlier")] : new Promise(() => {}); // the second visit: a slow answer
      },
      "GET /api/audits/cli/status": () => ({ czkawka_cli: false }),
      "POST /api/duplicates/earlier/ignore": () => ({ group_id: "earlier", status: "IGNORED" }),
    });
    const first = renderWithClient(<DuplicatesPage />);
    const ignore = (await screen.findByRole("button", { name: /Keep all/i })) as HTMLButtonElement;
    fireEvent.click(ignore);
    await waitFor(() => expect(asked).toBe(2));
    await waitFor(() => expect(ignore.disabled).toBe(false));

    first.unmount();
    await new Promise((resolve) => setTimeout(resolve, 0)); // the cache is cleared on the next tick
    renderWithClient(<DuplicatesPage />, first.client);
    await waitFor(() => expect(asked).toBe(3));
    expect(screen.queryByText("earlier-a.md")).toBeNull();
  });

  it("only compares a group of more than two files in the window", async () => {
    mockFetchRoutes({
      "GET /api/duplicates": () => [
        { ...group("three"), members: [member("three-a"), member("three-b"), member("three-c")] },
      ],
      "GET /api/audits/cli/status": () => ({ czkawka_cli: false }),
    });
    renderWithClient(<DuplicatesPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Compare Side-by-Side/i }));
    await screen.findByText(/more than two files/);
    expect(screen.queryByRole("button", { name: /Keep the left/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /Keep the right/i })).toBeNull();
  });
});
