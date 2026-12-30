import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import ActivityPanel from "../components/ActivityPanel";

const entry = {
  id: "1",
  at: "2026-12-29T10:00:00Z",
  actor: "app",
  action: "job read_new_files_job",
  words: "Read new files",
  target_kind: null,
  target_name: null,
  result: "done",
  duration_ms: 20,
  error: null,
  count: 3,
};
const record = {
  id: "2",
  created_at: "2026-12-29T10:00:00Z",
  finished_at: null,
  service: "deepseek",
  purpose: "sorting",
  file_names: ["bill.pdf"],
  size_bytes: 10,
  cost_usd: 0.01,
  outcome: "started",
};

function show(): string[] {
  const asked: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (address: string) => {
      asked.push(address);
      const body = address.startsWith("/api/sent")
        ? { total: 2, items: [record, { ...record, id: "3", outcome: "failed" }] }
        : { total: 1, entries: [entry] };
      return new Response(JSON.stringify(body), { status: 200 });
    })
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ActivityPanel />
    </QueryClientProvider>
  );
  return asked;
}

describe("ActivityPanel", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("lists the actions and asks again with the chosen filter", async () => {
    const asked = show();
    expect(await screen.findByText(/Read new files \(3 times in this hour\)/)).toBeTruthy();
    expect(asked[0]).toContain("actor=you"); // the first view is what you did
    fireEvent.change(screen.getByLabelText("Result"), { target: { value: "failed" } });
    await waitFor(() => expect(asked.some((a) => a.includes("result=failed"))).toBe(true));
    expect(screen.getByText("Export as CSV").getAttribute("href")).toBe("/api/activity/export?result=failed&actor=you");
  });

  it("shows the internal action in the title, not as text", async () => {
    show();
    const readable = await screen.findByText(/Read new files \(3 times in this hour\)/);
    expect(readable.getAttribute("title")).toBe("job read_new_files_job");
    expect(screen.queryByText(/job read_new_files_job/)).toBeNull();
  });

  it("says what left this PC, what is not known and what is an estimate", async () => {
    show();
    fireEvent.click(screen.getByRole("button", { name: "What left this PC" }));
    expect(
      await screen.findByText("Not known: the app stopped during this send", { selector: "td" })
    ).toBeTruthy();
    expect(screen.getByText("$0.0100 (estimate)")).toBeTruthy();
    expect(screen.getByText("Export as CSV").getAttribute("href")).toBe("/api/sent/export?");
  });
});
