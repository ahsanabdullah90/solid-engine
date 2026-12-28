import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createQueryClient } from "../api/queryClient";
import { PersonalVaultPanel } from "../components/PersonalVaultPanel";
import { ModulesContext, type Modules } from "../components/useModules";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const PASSPHRASE = "correct-horse-battery";

const item = {
  id: "v1",
  original_filename: "passport.pdf",
  original_path: "/private/passport.pdf",
  original_size_bytes: 10,
  backend: "AES_256_GCM",
  status: "SEALED",
};

/** A server that tells nothing about the size of the vault while it is locked. */
function server(start: { unlocked: boolean; seconds?: number }, more: object = {}) {
  const vault = { ...start };
  const calls = mockFetchRoutes({
    "GET /api/vault/status": () => ({
      unlocked: vault.unlocked,
      seconds_remaining: vault.unlocked ? (vault.seconds ?? 900) : 0,
      age_cli_available: false,
      default_backend: "AES_256_GCM",
      readable_copies: true,
      ...(vault.unlocked ? { sealed_count: 1, protected_bytes: 10 } : {}),
    }),
    "GET /api/vault/items": () => [item],
    "GET /api/vault/candidates": () => [
      { asset_id: "a2", filename: "tax.pdf", size_bytes: 5, root_label: "Private" },
    ],
    "GET /api/vault/readable-originals": () => ({ hold_days: 7, items: [] }),
    "POST /api/vault/unlock": () => {
      vault.unlocked = true;
      return { unlocked: true };
    },
    "POST /api/vault/lock": () => {
      vault.unlocked = false;
      return { unlocked: false, seconds_remaining: 0 };
    },
    ...more,
  });
  return { vault, calls };
}

const contentCalls = (calls: { url: string }[]) =>
  calls.filter((c) => /\/api\/vault\/(items|candidates|readable)/.test(c.url));
const cached = (client: ReturnType<typeof createQueryClient>) =>
  client.getQueryCache().findAll({ queryKey: ["vault", "content"] });
const everythingCached = (client: ReturnType<typeof createQueryClient>) =>
  JSON.stringify([
    client.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]),
    client.getMutationCache().getAll().map((m) => m.state),
  ]);

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the vault screen while locked", () => {
  it("asks for no names, and says a readable copy waits without naming it", async () => {
    const { calls } = server({ unlocked: false });
    renderWithClient(<PersonalVaultPanel />);
    await screen.findByText("Locked");
    await screen.findByText(/still have a readable copy/);
    expect(contentCalls(calls)).toEqual([]);
    expect(document.body.textContent).not.toMatch(/passport|tax\.pdf|Protected|\(1\)/);
  });

  it("removes what it showed, from the screen and the cache, when locked", async () => {
    server({ unlocked: true });
    const client = createQueryClient();
    renderWithClient(<PersonalVaultPanel />, client);
    await screen.findByText("passport.pdf");
    expect(cached(client).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Lock Now" }));
    expect(screen.queryByText("passport.pdf")).toBeNull();
    await screen.findByText("Vault locked and RAM key cleared.");
    expect(cached(client)).toEqual([]);
    expect(everythingCached(client)).not.toMatch(/passport|tax\.pdf/);
  });

  it("does not claim a lock that failed", async () => {
    server({ unlocked: true }, { "POST /api/vault/lock": () => ({ status: 500, body: {} }) });
    renderWithClient(<PersonalVaultPanel />);
    await screen.findByText("passport.pdf");
    fireEvent.click(screen.getByRole("button", { name: "Lock Now" }));
    await screen.findByText("Could not confirm the lock. The vault may still be open.");
    expect(screen.queryByText("Vault locked and RAM key cleared.")).toBeNull();
    await screen.findByText("passport.pdf");
  });

  it("closes by itself when the time runs out", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { vault } = server({ unlocked: true, seconds: 3 });
    const client = createQueryClient();
    renderWithClient(<PersonalVaultPanel />, client);
    await screen.findByText("passport.pdf");
    vault.unlocked = false;
    await act(() => vi.advanceTimersByTimeAsync(3500));
    expect(screen.queryByText("passport.pdf")).toBeNull();
    expect(cached(client)).toEqual([]);
  });

  it("closes when a check finds it locked elsewhere, and when a check fails", async () => {
    const { vault } = server({ unlocked: true });
    const client = createQueryClient();
    renderWithClient(<PersonalVaultPanel />, client);
    await screen.findByText("passport.pdf");
    vault.unlocked = false;
    await act(() => client.invalidateQueries({ queryKey: ["vault", "status"] }));
    await waitFor(() => expect(screen.queryByText("passport.pdf")).toBeNull());
    expect(cached(client)).toEqual([]);

    vault.unlocked = true;
    await act(() => client.invalidateQueries({ queryKey: ["vault", "status"] }));
    await screen.findByText("passport.pdf");
    server({ unlocked: true }, { "GET /api/vault/status": () => ({ status: 500, body: {} }) });
    await act(() => client.invalidateQueries({ queryKey: ["vault", "status"] }));
    await screen.findByText("State unknown");
    expect(screen.queryByText("passport.pdf")).toBeNull();
    expect(cached(client)).toEqual([]);
  });

  it("closes when the vault is switched off", async () => {
    const { vault } = server({ unlocked: true });
    const modules = (on: boolean): Modules => ({ isOn: () => on, ready: true, list: undefined, paused: false });
    const client = createQueryClient();
    const screenAt = (on: boolean) => (
      <ModulesContext.Provider value={modules(on)}>
        <PersonalVaultPanel />
      </ModulesContext.Provider>
    );
    const view = renderWithClient(screenAt(true), client);
    await screen.findByText("passport.pdf");
    vault.unlocked = false; // the server locks the vault when it is switched off
    const { QueryClientProvider } = await import("@tanstack/react-query");
    view.rerender(<QueryClientProvider client={client}>{screenAt(false)}</QueryClientProvider>);
    expect(screen.queryByText("passport.pdf")).toBeNull();
    await screen.findByText("Locked");
    expect(cached(client)).toEqual([]);
  });
});

describe("an action still running when the vault locks", () => {
  it("loads no names when it ends", async () => {
    let finish: (value: object) => void = () => {};
    const { calls } = server(
      { unlocked: true },
      { "POST /api/vault/seal": () => new Promise<object>((resolve) => (finish = resolve)) }
    );
    const client = createQueryClient();
    renderWithClient(<PersonalVaultPanel />, client);
    fireEvent.click(await screen.findByRole("button", { name: /Sensitive Candidates/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Seal to Vault" }));
    fireEvent.click(screen.getByRole("button", { name: "Lock Now" }));
    await screen.findByText("Vault locked and RAM key cleared.");
    const before = contentCalls(calls).length;
    await act(async () => {
      finish({ vault_item_id: "v2" });
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(contentCalls(calls).length).toBe(before);
    expect(cached(client)).toEqual([]);
    expect(document.body.textContent).not.toMatch(/passport|tax\.pdf/);
  });
});

describe("the passphrase", () => {
  it("does not wait in the box when the vault is unlocked from elsewhere", async () => {
    const { vault } = server({ unlocked: false });
    const client = createQueryClient();
    renderWithClient(<PersonalVaultPanel />, client);
    await screen.findByText("Locked");
    fireEvent.change(screen.getByLabelText("Vault passphrase"), { target: { value: PASSPHRASE } });
    vault.unlocked = true;
    await act(() => client.invalidateQueries({ queryKey: ["vault", "status"] }));
    await screen.findByText("passport.pdf");
    vault.unlocked = false;
    await act(() => client.invalidateQueries({ queryKey: ["vault", "status"] }));
    await screen.findByText("Locked");
    expect(screen.getByLabelText<HTMLInputElement>("Vault passphrase").value).toBe("");
  });

  it("is in no cache and no message, also when the unlock is refused", async () => {
    server(
      { unlocked: false },
      {
        "POST /api/vault/unlock": () => ({
          status: 422,
          body: { detail: [{ msg: "bad", input: PASSPHRASE }] },
        }),
      }
    );
    const client = createQueryClient();
    renderWithClient(<PersonalVaultPanel />, client);
    await screen.findByText("Locked");
    fireEvent.change(screen.getByLabelText("Vault passphrase"), { target: { value: PASSPHRASE } });
    fireEvent.click(screen.getByRole("button", { name: "Unlock Vault" }));
    await screen.findByText("Could not unlock the vault.");
    expect(document.body.textContent).not.toContain(PASSPHRASE);
    expect(everythingCached(client)).not.toContain(PASSPHRASE);
  });
});

describe("checking the passphrase", () => {
  it("says how many sealed files it opens, until the lock", async () => {
    const { vault } = server(
      { unlocked: false },
      {
        "POST /api/vault/unlock": () => {
          vault.unlocked = true;
          return { unlocked: true, opened: 1, tried: 2 };
        },
      }
    );
    renderWithClient(<PersonalVaultPanel />);
    await screen.findByText("Locked");
    fireEvent.change(screen.getByLabelText("Vault passphrase"), { target: { value: PASSPHRASE } });
    fireEvent.click(screen.getByRole("button", { name: "Unlock Vault" }));
    await screen.findByText(/opens 1 of 2 sealed file/);
    fireEvent.click(screen.getByRole("button", { name: "Lock Now" }));
    await screen.findByText("Vault locked and RAM key cleared.");
    expect(screen.queryByText(/opens 1 of 2/)).toBeNull();
  });

  it("asks a second time before the first seal, and keeps it out of the cache", async () => {
    const sent: unknown[] = [];
    server(
      { unlocked: true },
      {
        "POST /api/vault/seal": ({ body }: { body?: unknown }) => {
          sent.push(body);
          return sent.length === 1
            ? { status: 428, body: { detail: "Type the passphrase again." } }
            : { vault_item_id: "v2" };
        },
      }
    );
    const client = createQueryClient();
    renderWithClient(<PersonalVaultPanel />, client);
    fireEvent.click(await screen.findByRole("button", { name: /Sensitive Candidates/ }));
    expect(screen.queryByLabelText("Vault passphrase again")).toBeNull();
    const seal = () => screen.getByRole<HTMLButtonElement>("button", { name: "Seal to Vault" });
    fireEvent.click(await screen.findByRole("button", { name: "Seal to Vault" }));
    const again = await screen.findByLabelText("Vault passphrase again");
    fireEvent.change(again, { target: { value: PASSPHRASE } });
    await waitFor(() => expect(seal().disabled).toBe(false));
    fireEvent.click(seal());
    await screen.findByText(/File encrypted/);
    expect(sent[1]).toMatchObject({ passphrase_again: PASSPHRASE });
    expect(screen.queryByLabelText("Vault passphrase again")).toBeNull();
    expect(everythingCached(client)).not.toContain(PASSPHRASE);
  });
});
