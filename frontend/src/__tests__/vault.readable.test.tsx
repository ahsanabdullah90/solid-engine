import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PersonalVaultPanel } from "../components/PersonalVaultPanel";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Readable vault copies", () => {
  it("asks twice and only then removes the readable copy", async () => {
    const calls = mockFetchRoutes({
      "GET /api/vault/status": () => ({
        unlocked: true,
        seconds_remaining: 900,
        age_cli_available: false,
        default_backend: "AES_256_GCM",
        sealed_count: 1,
        protected_bytes: 100,
      }),
      "GET /api/vault/items": () => [],
      "GET /api/vault/candidates": () => [],
      "GET /api/vault/readable-originals": () => ({
        hold_days: 7,
        items: [
          {
            vault_item_id: "v1",
            filename: "passport.pdf",
            size_bytes: 100,
            age_days: 8,
            hold_days: 7,
            days_left: 0,
            ready: true,
          },
        ],
      }),
      "POST /api/vault/readable-originals/v1/remove": () => ({ freed_bytes: 100 }),
    });

    renderWithClient(<PersonalVaultPanel />);
    const first = await screen.findByText("Remove the readable copy now");

    fireEvent.click(first);
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    fireEvent.click(screen.getByText("Click again to remove it for good"));

    await waitFor(() => {
      expect(calls.find((c) => c.method === "POST")?.url).toBe(
        "/api/vault/readable-originals/v1/remove"
      );
    });
  });

  it("shows the days left during the hold and no remove button", async () => {
    mockFetchRoutes({
      "GET /api/vault/status": () => ({
        unlocked: true,
        seconds_remaining: 900,
        age_cli_available: false,
        default_backend: "AES_256_GCM",
        sealed_count: 1,
        protected_bytes: 100,
      }),
      "GET /api/vault/items": () => [],
      "GET /api/vault/candidates": () => [],
      "GET /api/vault/readable-originals": () => ({
        hold_days: 7,
        items: [
          {
            vault_item_id: "v2",
            filename: "id.pdf",
            size_bytes: 50,
            age_days: 1,
            hold_days: 7,
            days_left: 6,
            ready: false,
          },
        ],
      }),
    });

    renderWithClient(<PersonalVaultPanel />);
    expect(await screen.findByText("6 day(s) left")).toBeTruthy();
    expect(screen.queryByText("Remove the readable copy now")).toBeNull();
  });
});
