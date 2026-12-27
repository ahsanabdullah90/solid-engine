import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { mockFetchRoutes } from "./testUtils";

const NAMES: Array<[string, string, string[]]> = [
  ["duplicates", "Duplicates", []],
  ["vault", "Personal vault", []],
  ["backups", "Backups", []],
  ["cloud-storage", "Cloud storage", []],
  ["expiry-dates", "Expiry dates", []],
  ["search", "Search", []],
  ["chat", "Project chat", ["search"]],
];

const list = (off: string[], readable = true) => ({
  readable,
  modules: NAMES.map(([key, name, needs]) => ({ key, name, needs, on: !off.includes(key) })),
});

const menu = () => within(screen.getByRole("navigation", { name: "Workspace navigation" }));

const openFeatures = async () => {
  fireEvent.click(menu().getByRole("button", { name: "Features" }));
  await screen.findByRole("switch", { name: "Search" });
};

describe("switching features", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("hides what is off, does not call it, and shows the notice at its address", async () => {
    const off = ["duplicates", "expiry-dates", "search", "chat"];
    const calls = mockFetchRoutes({ "GET /api/modules": () => list(off) });
    render(<App />);
    await waitFor(() => expect(menu().queryByRole("button", { name: /Duplicates & Diff/ })).toBeNull());
    expect(screen.queryByRole("button", { name: /Ask Your Projects/ })).toBeNull();
    expect(screen.getByPlaceholderText("Quick search assets...").closest("form")?.hidden).toBe(true);

    fireEvent.keyDown(window, { key: "4" });
    expect(await screen.findByText("This feature is switched off.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Open Features" }));
    expect(await screen.findByRole("switch", { name: "Duplicates" })).toHaveProperty("ariaChecked", "false");
    expect(calls.some((c) => c.url.startsWith("/api/duplicates") || c.url.startsWith("/api/expiries"))).toBe(false);
  });

  it("asks before switching off, and takes Chat with Search", async () => {
    let off: string[] = [];
    const calls = mockFetchRoutes({
      "GET /api/modules": () => list(off),
      "PUT /api/modules/search": () => {
        off = ["search", "chat"];
        return list(off);
      },
    });
    render(<App />);
    await openFeatures();

    fireEvent.click(screen.getByRole("switch", { name: "Search" }));
    const confirm = screen.getByRole("group", { name: "Confirm" });
    expect(confirm.textContent).toContain("Project chat needs Search, so Project chat is switched off too.");
    expect(calls.some((c) => c.method === "PUT")).toBe(false);

    fireEvent.click(within(confirm).getByRole("button", { name: "Switch off both" }));
    await waitFor(() =>
      expect(screen.getByRole("switch", { name: "Project chat" }).getAttribute("aria-checked")).toBe("false")
    );
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ on: false, with_others: true });
    expect(screen.queryByRole("button", { name: /Ask Your Projects/ })).toBeNull();
  });

  it("switches a simple feature at once", async () => {
    const calls = mockFetchRoutes({
      "GET /api/modules": () => list([]),
      "PUT /api/modules/duplicates": () => list(["duplicates"]),
    });
    render(<App />);
    await openFeatures();

    fireEvent.click(screen.getByRole("switch", { name: "Duplicates" }));
    await waitFor(() =>
      expect(screen.getByRole("switch", { name: "Duplicates" }).getAttribute("aria-checked")).toBe("false")
    );
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ on: false, with_others: false });
  });

  it("says paused, not switched off, when the list could not be read", async () => {
    mockFetchRoutes({ "GET /api/modules": () => list(NAMES.map(([key]) => key), false) });
    render(<App />);
    expect(await screen.findByText("Backups paused")).toBeTruthy();
    expect(screen.queryByText("Backups are off")).toBeNull();

    fireEvent.keyDown(window, { key: "4" });
    expect(
      await screen.findByText("The on/off list could not be read, so this feature is paused.")
    ).toBeTruthy();
    expect(screen.queryByText("This feature is switched off.")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Open Features" }));
    expect((await screen.findByRole("alert")).textContent).toContain("could not be read");
  });

  it("closes the chat when Chat goes off, so it does not open by itself later", async () => {
    let off: string[] = [];
    mockFetchRoutes({
      "GET /api/modules": () => list(off),
      "PUT /api/modules/chat": (call) => {
        off = (call.body as { on: boolean }).on ? [] : ["chat"];
        return list(off);
      },
    });
    render(<App />);
    await openFeatures();
    fireEvent.click(screen.getByRole("button", { name: /Ask Your Projects/ }));
    expect(screen.getByPlaceholderText(/Ask about your project docs/)).toBeTruthy();

    const chat = () => screen.getByRole("switch", { name: "Project chat" });
    fireEvent.click(chat());
    await waitFor(() => expect(chat().getAttribute("aria-checked")).toBe("false"));
    expect(screen.queryByPlaceholderText(/Ask about your project docs/)).toBeNull();
    fireEvent.click(chat());
    await waitFor(() => expect(chat().getAttribute("aria-checked")).toBe("true"));
    expect(screen.queryByPlaceholderText(/Ask about your project docs/)).toBeNull();
  });
});
