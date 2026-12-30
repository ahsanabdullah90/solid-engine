import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import MoveGate, { MoveStatus, POLL_MS } from "../components/MoveGate";

const OFFER: MoveStatus = {
  question: "offer",
  step: null,
  old_folder: null,
  running: false,
  cancelling: false,
  can_cancel: false,
  problem: null,
  left_behind: null,
  left_behind_bytes: 0,
  old_folder_gone: false,
  can_keep: false,
};

/** A move part that says `now.status`; null means the app answers instead. */
function movePart(status: MoveStatus | null) {
  const now = { status };
  const posts: { path: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posts.push({ path: input, body: init.body ? JSON.parse(String(init.body)) : undefined });
      return new Response("null", { status: 202 });
    }
    if (input === "/api/health") {
      return new Response(JSON.stringify({ status: now.status ? "moving" : "ok" }));
    }
    if (!now.status) throw new Error(`the app has no ${input}`);
    return new Response(JSON.stringify(now.status));
  });
  return { now, posts };
}

const shown = (reload = vi.fn()) =>
  render(
    <MoveGate reload={reload}>
      <p>the app</p>
    </MoveGate>,
  );

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the move screen", () => {
  it("shows the app when no move part answers", async () => {
    movePart(null);
    shown();
    expect(await screen.findByText("the app")).toBeTruthy();
  });

  it("begins from the folder typed, without the quotation marks Windows adds", async () => {
    const { posts } = movePart(OFFER);
    shown();
    fireEvent.change(await screen.findByLabelText(/Old folder/), {
      target: { value: '"D:\\Solid"' },
    });
    fireEvent.click(screen.getByText("Bring my data"));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toEqual({
      path: "/api/move/begin",
      body: { folder: "D:\\Solid", models: true },
    });
  });

  it("asks once more before starting fresh", async () => {
    const { posts } = movePart(OFFER);
    shown();
    fireEvent.click(await screen.findByText("Start fresh"));
    expect(screen.getByText(/not brought in later/)).toBeTruthy();
    expect(posts).toEqual([]);
    fireEvent.click(screen.getByText("Yes, start fresh"));
    await waitFor(() => expect(posts[0]?.body).toEqual({ confirmed: true }));
  });

  it("shows the step under way and lets it be cancelled", async () => {
    const { posts } = movePart({
      ...OFFER,
      question: "resume",
      step: "verifying",
      old_folder: "D:\\Solid",
      running: true,
      can_cancel: true,
    });
    shown();
    expect((await screen.findByRole("status")).textContent).toMatch(/Comparing every file/);
    fireEvent.click(screen.getByText("Cancel"));
    await waitFor(() => expect(posts[0]?.path).toBe("/api/move/cancel"));
  });

  it("goes on by itself after a restart, once", async () => {
    const { posts } = movePart({ ...OFFER, question: "resume", step: "copying", can_cancel: true });
    shown();
    await waitFor(() => expect(posts.map((p) => p.path)).toEqual(["/api/move/resume"]));
    await new Promise((done) => setTimeout(done, POLL_MS * 1.5));
    expect(posts.length).toBe(1);
  });

  it("does not retry by itself after a failure, and says what happened", async () => {
    const { posts } = movePart({
      ...OFFER,
      question: "resume",
      step: "copying",
      problem: "The disk is full.",
    });
    shown();
    expect((await screen.findByRole("alert")).textContent).toBe("The disk is full.");
    expect(screen.getByText("Try again")).toBeTruthy();
    expect(posts).toEqual([]);
  });

  it("offers only a fresh start when the old folder cannot be reached", async () => {
    movePart({
      ...OFFER,
      question: "resume",
      step: "copying",
      old_folder_gone: true,
      problem: "The old folder cannot be reached.",
    });
    shown();
    expect(await screen.findByText("Start fresh")).toBeTruthy();
    expect(screen.queryByText("Try again")).toBeNull();
  });

  it("offers to keep a finished copy first, after a warning", async () => {
    const { posts } = movePart({
      ...OFFER,
      question: "resume",
      step: "switched",
      old_folder_gone: true,
      can_keep: true,
      problem: "The old folder cannot be reached.",
    });
    shown();
    fireEvent.click(await screen.findByText("Keep the data copied here"));
    expect(screen.getByText(/cannot be asked whether it was used/)).toBeTruthy();
    expect(posts).toEqual([]);
    fireEvent.click(screen.getByText("Yes, keep it"));
    await waitFor(() => expect(posts[0]).toEqual({ path: "/api/move/keep", body: { confirmed: true } }));
    expect(screen.getByText("Start fresh")).toBeTruthy();
  });

  it("loads the page again once the app answers", async () => {
    const reload = vi.fn();
    const { now } = movePart(OFFER);
    shown(reload);
    await screen.findByText("Start fresh");
    now.status = null;
    await waitFor(() => expect(reload).toHaveBeenCalled(), { timeout: POLL_MS * 3 });
  });
});
