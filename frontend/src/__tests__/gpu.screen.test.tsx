import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createQueryClient } from "../api/queryClient";
import WorkloadPanel from "../components/WorkloadPanel";
import GpuPipelinePage from "../pages/GpuPipelinePage";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

const setting = (value: number | boolean) => ({ value, default: value, overridden: false });
const SETTINGS = {
  daily_api_spend_cap_usd: setting(2),
  gpu_idle_unload_seconds: setting(90),
  private_categories_stay_local: setting(false),
  enable_local_gpu: setting(true),
};
const SCREEN = {
  "GET /api/gpu/status": () => ({
    enabled: true,
    cuda_available: false,
    device_name: "CPU fallback",
    vram_used_mb: 0,
    vram_total_mb: 0,
    loaded_models: [],
  }),
  "GET /api/gpu/vlm": () => ({ reachable: true, model: "m", loaded: false }),
  "GET /api/gpu/jobs": () => ({ available: true, paused: false, queued: [], running: [], recent: [] }),
  "GET /api/usage/breakdown": () => ({ today_spend_usd: 0, daily_cap_usd: 2, providers: [], smart_rule_hits_total: 0 }),
  "GET /api/roots": () => [],
  "GET /api/settings/api-keys": () => ({
    anthropic: { configured: false, source: "none", masked: null, model: "a" },
    deepseek: { configured: false, source: "none", masked: null, model: "d" },
  }),
};

const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const SWITCHES = [/Switch to CPU|Enable Local GPU/, /Allow cloud|Keep these/, "60s", "$5"];

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AI & GPU screen", () => {
  it("offers no switch before its state is known", async () => {
    mockFetchRoutes({ ...SCREEN, "GET /api/settings/runtime": () => ({ status: 500, body: { detail: "no database" } }) });
    renderWithClient(<GpuPipelinePage />);
    await screen.findByText(/Could not load everything \(no database\)/);
    expect(screen.queryByText(/stay on this computer\. No cloud AI/)).toBeNull();
    expect(SWITCHES.map((name) => button(name).disabled)).toEqual([true, true, true, true]);
  });

  it("keeps the values after a failed refresh, marks them old and locks the buttons", async () => {
    let failing = false;
    mockFetchRoutes({
      ...SCREEN,
      "GET /api/settings/runtime": () => (failing ? { status: 500, body: { detail: "no database" } } : SETTINGS),
    });
    const client = createQueryClient();
    renderWithClient(<GpuPipelinePage />, client);
    await screen.findByText(/Files in private categories may use cloud AI/);
    await waitFor(() => expect(button("$5").disabled).toBe(false));
    failing = true;
    await client.invalidateQueries({ queryKey: ["system"] });
    await screen.findByText(/What you see may be old/);
    expect(screen.getByText(/Files in private categories may use cloud AI/)).toBeTruthy();
    expect(SWITCHES.map((name) => button(name).disabled)).toEqual([true, true, true, true]);
    failing = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(button("$5").disabled).toBe(false));
  });

  it("locks the background work controls after a failed refresh", async () => {
    let failing = false;
    mockFetchRoutes({
      "GET /api/workload": () =>
        failing
          ? { status: 500, body: { detail: "no database" } }
          : { paused: false, schedule: "idle", approval_mode: "manual", run_now_until: null, state: "working",
              reason: null, waiting_to_read: 1, listed_only: 0, read: 0, checked_at: null },
    });
    const client = createQueryClient();
    renderWithClient(<WorkloadPanel />, client);
    await screen.findByText("Working");
    failing = true;
    await client.invalidateQueries({ queryKey: ["workload"] });
    await screen.findByText(/What you see may be old/);
    expect(button("Run now").disabled).toBe(true);
    expect(button(/Pause everything/).disabled).toBe(true);
    expect(screen.getByText("Working")).toBeTruthy();
  });
});
