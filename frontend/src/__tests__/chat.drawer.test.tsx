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
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const CONVERSATION = {
  id: "c1",
  title: "New chat",
  scope_type: null,
  scope_id: null,
  private: false,
  updated_at: "2026-12-30T12:00:00Z",
};

/** A server with one conversation that keeps what is asked in it. */
function server(answer: Record<string, unknown> = {}, more: Record<string, () => unknown> = {}) {
  const turns: unknown[] = [];
  const reply = {
    answer: "Five years.",
    model_used: "x",
    method: "claude",
    note: null,
    is_private_local: false,
    citations: [],
    ...answer,
  };
  return mockFetchRoutes({
    "/api/projects": () => [{ id: "p1", name: "Alpha" }],
    "/api/categories": () => [],
    "GET /api/chat/conversations": () => [],
    "POST /api/chat/conversations": () => ({ status: 201, body: CONVERSATION }),
    "GET /api/chat/conversations/c1": () => ({ ...CONVERSATION, turns }),
    "POST /api/chat/ask": () => {
      turns.push({ ...reply, question: "How long is the warranty?", forgotten: false });
      return reply;
    },
    ...more,
  });
}

async function ask(answer: Record<string, unknown>) {
  const calls = server(answer);
  renderWithClient(<ProjectChatDrawer open onClose={() => {}} />);
  send("How long is the warranty?");
  return calls;
}

function send(question: string) {
  fireEvent.change(screen.getByPlaceholderText(/Ask about your project docs/), { target: { value: question } });
  fireEvent.click(screen.getByRole("button", { name: /^Ask/ }));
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

  it.each([
    ["passages", "No answer"],
    ["claude", "Answered by Claude Haiku"],
  ])("labels a not-found answer of %s as: %s", async (method, label) => {
    // An AI that was asked stays named: it is how the person knows what was sent.
    await ask({ method, answer: "Not found in your files." });
    expect(await screen.findByText(label)).toBeTruthy();
  });

  it("labels a local AI answer", async () => {
    await ask({ method: "local_ai", is_private_local: true });
    expect(await screen.findByText("Answered by local AI on this computer")).toBeTruthy();
  });
});

describe("Kept conversations", () => {
  const kept = (more: Record<string, unknown> = {}) => ({ ...CONVERSATION, title: "Warranty", ...more });
  const turn = (more: Record<string, unknown> = {}) => ({
    question: "How long is the warranty?",
    answer: "Five years.",
    method: "claude",
    note: null,
    citations: [],
    forgotten: false,
    ...more,
  });
  const show = () => renderWithClient(<ProjectChatDrawer open onClose={() => {}} />);

  it("starts one with the first question and sends it along", async () => {
    const calls = await ask({});
    expect(await screen.findByText("Five years.")).toBeTruthy();
    const asked = calls.find((c) => c.url === "/api/chat/ask")!;
    expect(asked.body).toEqual({ question: "How long is the warranty?", provider: "auto", conversation_id: "c1" });
    expect(localStorage.getItem("solid.chat.conversation")).toBe("c1");
  });

  it("opens the last one again, with its scope fixed, its private mark and a removed answer", async () => {
    localStorage.setItem("solid.chat.conversation", "c1");
    const one = kept({ scope_type: "PROJECT", scope_id: "p1", private: true });
    server({}, {
      "GET /api/chat/conversations": () => [one],
      "GET /api/chat/conversations/c1": () => ({ ...one, turns: [turn({ answer: "", forgotten: true })] }),
    });
    show();
    expect(await screen.findByText(/This answer was removed, because a file it used was sealed/)).toBeTruthy();
    const scope = screen.getByRole<HTMLSelectElement>("combobox", { name: "Which files" });
    await waitFor(() => expect(scope.value).toBe("PROJECT:p1"));
    expect(scope.disabled).toBe(true);
    const marks = await screen.findAllByText("Stays on this computer");
    expect(marks[0].getAttribute("title")).toBe("It used something private, so all its answers are made here.");
  });

  it("starts anew, with no error, when the last one was deleted", async () => {
    localStorage.setItem("solid.chat.conversation", "gone");
    server({}, {
      "GET /api/chat/conversations/gone": () => ({ status: 404, body: { detail: "No such conversation." } }),
    });
    show();
    await waitFor(() => expect(localStorage.getItem("solid.chat.conversation")).toBeNull());
    expect(screen.queryByText(/No such conversation/)).toBeNull();
    expect(screen.getByRole<HTMLSelectElement>("combobox", { name: "Which files" }).disabled).toBe(false);
  });

  it("makes no row until a question is asked, and then for the chosen files", async () => {
    localStorage.setItem("solid.chat.conversation", "c1");
    const calls = server();
    show();
    await screen.findByRole("option", { name: "Alpha" });
    fireEvent.click(screen.getByRole("button", { name: "New conversation" }));
    fireEvent.click(screen.getByRole("button", { name: "New conversation" }));
    const made = () => calls.filter((c) => c.method === "POST" && c.url === "/api/chat/conversations");
    expect(made()).toEqual([]);
    expect(localStorage.getItem("solid.chat.conversation")).toBeNull();
    const scope = screen.getByRole<HTMLSelectElement>("combobox", { name: "Which files" });
    await waitFor(() => expect(scope.disabled).toBe(false));
    fireEvent.change(scope, { target: { value: "PROJECT:p1" } });
    send("How long is the warranty?");
    await waitFor(() => expect(made()[0]?.body).toEqual({ scope_type: "PROJECT", scope_id: "p1" }));
    expect(made()).toHaveLength(1);
  });

  it("shows a running and an unkept answer only in its own conversation, and does not switch back", async () => {
    localStorage.setItem("solid.chat.conversation", "c1");
    let fail = () => {};
    const other = kept({ id: "c2", title: "Kitchen" });
    server({}, {
      "GET /api/chat/conversations": () => [kept(), other],
      "GET /api/chat/conversations/c2": () => ({ ...other, turns: [] }),
      "POST /api/chat/ask": async () => {
        await new Promise<void>((done) => (fail = done));
        return { status: 500, body: { detail: "boom" } };
      },
    });
    show();
    await screen.findByRole("button", { name: "Kitchen" });
    send("How long is the warranty?");
    expect(await screen.findByText("How long is the warranty?")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Kitchen" }));
    expect(screen.queryByText("How long is the warranty?")).toBeNull();
    fail();
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: /^Ask/ }).disabled).toBe(false));
    expect(screen.queryByText(/boom/)).toBeNull();
    expect(localStorage.getItem("solid.chat.conversation")).toBe("c2");
    fireEvent.click(screen.getByRole("button", { name: "Warranty" }));
    expect(await screen.findByText(/boom/)).toBeTruthy();
  });

  it("renames one, and deletes one only after asking", async () => {
    const calls = server({}, {
      "GET /api/chat/conversations": () => [kept()],
      "PATCH /api/chat/conversations/c1": () => kept({ title: "Kitchen" }),
      "DELETE /api/chat/conversations/c1": () => ({ removed: true }),
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Rename Warranty" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Conversation name" }), { target: { value: "Kitchen" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ title: "Kitchen" }));

    fireEvent.click(await screen.findByRole("button", { name: "Delete Warranty" }));
    expect(confirm).toHaveBeenCalledWith("Delete this conversation? It can't be brought back.");
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Delete Warranty" }));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE")).toBe(true));
  });

  it("still shows the notice of a search that failed and was not kept", async () => {
    server({}, {
      "POST /api/chat/ask": () => ({
        answer: "The chat could not search your files just now.",
        model_used: "none",
        method: "passages",
        note: null,
        is_private_local: true,
        citations: [],
      }),
    });
    show();
    send("How long is the warranty?");
    expect(await screen.findByText("The chat could not search your files just now.")).toBeTruthy();
    expect(screen.getByText("How long is the warranty?")).toBeTruthy();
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
