import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import MoveBand, { RESTART_POLL_MS } from "../components/MoveBand";

function app(check: object) {
  const posts: string[] = [];
  const now = { health: "ok" as string | null };
  vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posts.push(input);
      return new Response(null, { status: 202 });
    }
    if (input === "/api/health") {
      if (!now.health) throw new Error("away");
      return new Response(JSON.stringify({ status: now.health }));
    }
    return new Response(JSON.stringify(check));
  });
  return { posts, now };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the band after a move", () => {
  it("shows nothing in a copy that never moved", async () => {
    app({ state: null });
    const { container } = render(<MoveBand />);
    await new Promise((done) => setTimeout(done, 20));
    expect(container.innerHTML).toBe("");
  });

  it("accepts, and loads the page again once the app has gone and come back", async () => {
    const { posts, now } = app({ state: "check", can_cancel: true });
    const reload = vi.fn();
    render(<MoveBand reload={reload} />);
    fireEvent.click(await screen.findByText("Accept the move"));
    await waitFor(() => expect(posts).toEqual(["/api/move/accept"]));
    now.health = null;
    await new Promise((done) => setTimeout(done, RESTART_POLL_MS * 1.2));
    expect(reload).not.toHaveBeenCalled();
    now.health = "ok";
    await waitFor(() => expect(reload).toHaveBeenCalled(), { timeout: RESTART_POLL_MS * 2 });
  }, 15000);

  it("asks once more before cancelling", async () => {
    const { posts } = app({ state: "check", can_cancel: true });
    render(<MoveBand />);
    fireEvent.click(await screen.findByText("Cancel the move"));
    expect(posts).toEqual([]);
    fireEvent.click(screen.getByText("Yes, cancel"));
    await waitFor(() => expect(posts).toEqual(["/api/move/cancel"]));
  });

  it("offers no cancel once there is no way back", async () => {
    app({ state: "check", can_cancel: false });
    render(<MoveBand />);
    expect(await screen.findByText("Accept the move")).toBeTruthy();
    expect(screen.queryByText("Cancel the move")).toBeNull();
  });

  it("says where the old copy is, names keys to enter again, and can be closed", async () => {
    const { posts } = app({
      state: "done",
      old_folder: "D:\\Solid",
      unopened_secrets: ["deepseek_api_key"],
    });
    render(<MoveBand />);
    expect(await screen.findByText(/D:\\Solid/)).toBeTruthy();
    expect(screen.getByText(/deepseek_api_key/)).toBeTruthy();
    fireEvent.click(screen.getByText("Close"));
    await waitFor(() => expect(posts).toEqual(["/api/move/dismiss"]));
    expect(screen.queryByText("Close")).toBeNull();
  });
});
