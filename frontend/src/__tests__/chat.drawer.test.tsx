import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import ProjectChatDrawer from "../components/ProjectChatDrawer";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

class OfflineWebSocket {
  onopen: (() => void) | null = null;
  onmessage: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  close(): void {}
  send(): void {}
}

beforeEach(() => {
  vi.stubGlobal("WebSocket", OfflineWebSocket);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function ask(answer: Record<string, unknown>) {
  const calls = mockFetchRoutes({
    "/api/projects": () => [],
    "/api/categories": () => [],
    "POST /api/chat/ask": () => ({
      answer: "Five years.",
      model_used: "x",
      method: "claude",
      note: null,
      is_private_local: false,
      citations: [],
      ...answer,
    }),
  });
  renderWithClient(<ProjectChatDrawer open onClose={() => {}} />);
  fireEvent.change(screen.getByPlaceholderText(/Ask about your project docs/), {
    target: { value: "How long is the warranty?" },
  });
  fireEvent.click(screen.getByRole("button", { name: /Ask/ }));
  return calls;
}

describe("Project chat drawer", () => {
  it("offers only Auto and This computer only", () => {
    mockFetchRoutes({ "/api/projects": () => [], "/api/categories": () => [] });
    renderWithClient(<ProjectChatDrawer open onClose={() => {}} />);
    expect(screen.getByRole("option", { name: "Auto (private files stay on this computer)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "This computer only" })).toBeTruthy();
    expect(screen.queryByText(/RTX 3070 Ti/)).toBeNull();
    expect(screen.queryByText(/DeepSeek \(Fast/)).toBeNull();
    expect(screen.queryByText(/Claude \(Deep/)).toBeNull();
  });

  it("says who answered and hides the private badge for a cloud answer", async () => {
    await ask({ method: "claude", is_private_local: false });
    expect(await screen.findByText("Answered by Claude Haiku")).toBeTruthy();
    expect(screen.queryByText("Stayed on this computer")).toBeNull();
  });

  it("shows the local badge and the note for the passages answer", async () => {
    await ask({
      method: "passages",
      is_private_local: true,
      note: "Private files are answered on this computer only, and local AI is not installed.",
    });
    expect(await screen.findByText("Best-matching passages (no AI)")).toBeTruthy();
    expect(screen.getByText("Stayed on this computer")).toBeTruthy();
    expect(screen.getByText(/local AI is not installed/)).toBeTruthy();
  });

  it("opens a PDF source at its page, shows its passage and says what the check does not prove", async () => {
    await ask({
      citations: [
        {
          index: 1,
          asset_id: "a1",
          filename: "warranty.pdf",
          full_path: "/demo/warranty.pdf",
          snippet: "The warranty runs for five years.",
          page_number: 7,
          heading: null,
          chunk_index: 0,
        },
      ],
    });
    const link = await screen.findByRole("link", { name: /warranty/ });
    expect(link.getAttribute("href")).toBe("/api/assets/a1/preview#page=7");
    expect(screen.queryByText("The warranty runs for five years.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Passage" }));
    expect(screen.getByText("The warranty runs for five years.")).toBeTruthy();
    expect(screen.getByText(/does not prove the file was read/)).toBeTruthy();
  });

  it("labels a local AI answer", async () => {
    await ask({ method: "local_ai", is_private_local: true });
    expect(await screen.findByText("Answered by local AI on this computer")).toBeTruthy();
  });
});

describe("Sidebar hardware pod", () => {
  it("claims no hardware while offline: no card, no VRAM, not even Processor only", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("backend offline"))));
    render(<App />);
    expect(await screen.findByText("Hardware not known yet")).toBeTruthy();
    expect(screen.queryByText("Processor only")).toBeNull();
    await waitFor(() => {
      expect(screen.queryByText(/RTX 3070 Ti/)).toBeNull();
      expect(screen.queryByText(/GB VRAM/)).toBeNull();
    });
  });
});
