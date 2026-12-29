import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import StopAppButton from "../components/StopAppButton";
import BackupsPage from "../pages/BackupsPage";
import DrivesPage from "../pages/DrivesPage";
import GpuPipelinePage from "../pages/GpuPipelinePage";
import SystemCheckPage from "../pages/SystemCheckPage";
import AddonInstallButton from "../components/AddonInstallButton";
import GpuModelsNotice from "../components/GpuModelsNotice";
import ApiKeysCard from "../components/ApiKeysCard";
import SetupGuideCard from "../components/SetupGuideCard";
import { mockFetchRoutes, renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("SystemCheckPage", () => {
  it("shows each module's level with how to improve it, and checks again", async () => {
    const report = {
      checked_at: "2026-12-12T10:00:00Z",
      computer: {
        os: "Windows 11",
        cpu_threads: 16,
        ram_gb: 15.3,
        graphics: "AMD Radeon(TM) Graphics",
        graphics_note: "AMD Radeon(TM) Graphics is not used for AI (only NVIDIA cards are supported for now).",
        local_ai_on: true,
      },
      models: { folder: "C:\\Apps\\solid-engine\\.solid_models", size_mb: 463.7 },
      found: [{ label: "robocopy (Windows copy)", found: true }],
      search_index: { model: "intfloat/multilingual-e5-small", ready: 40, total: 100 },
      waiting_to_read: 0,
      waiting_to_transcribe: 0,
      modules: [
        { key: "search", name: "Search", level: "reduced", now: "Keyword search only.", why: "Smart search add-on is not installed.", improve: ["Install the smart search add-on."], addon: null },
        { key: "vault", name: "Personal vault", level: "full", now: "Encrypts private files with AES-256.", why: "", improve: [], addon: null },
      ],
    };
    const calls = mockFetchRoutes({ "GET /api/system/check": () => report });

    renderWithClient(<SystemCheckPage />);
    expect(await screen.findByText("Keyword search only.")).toBeTruthy();
    expect(screen.getByText("Install the smart search add-on.")).toBeTruthy();
    expect(screen.getByText(/only NVIDIA cards/)).toBeTruthy();
    expect(screen.getByText("1 Reduced")).toBeTruthy();
    expect(screen.getByText(/463.7 MB, kept in the app/)).toBeTruthy();
    expect(screen.getByText(/40 of 100 files are searchable by meaning/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Check again/ }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/system/check?refresh=true")).toBe(true));
  });

  it("downloads an add-on only after the user confirms its size", async () => {
    const report = {
      checked_at: "2026-12-12T10:00:00Z",
      computer: { os: "Windows 11", cpu_threads: 16, ram_gb: 15.3, graphics: null, graphics_note: "None", local_ai_on: true },
      models: { folder: "C:\\Apps\\solid-engine\\.solid_models", size_mb: 0 },
      found: [],
      search_index: { model: "intfloat/multilingual-e5-small", ready: 40, total: 100 },
      waiting_to_read: 0,
      waiting_to_transcribe: 4,
      modules: [
        { key: "media", name: "Audio and video", level: "off", now: "Tracked only.", why: "The transcription add-on is not installed.", improve: [], addon: "transcription" },
      ],
    };
    const idle = { key: "transcription", label: "Transcription", ready: false, download_mb: 566, downloads: ["the transcription add-on", "the small speech model"], state: "idle", step: "", error: null };
    const calls = mockFetchRoutes({
      "GET /api/system/check": () => report,
      "GET /api/system/addons/transcription": () => idle,
      "POST /api/system/addons/transcription/install": () => ({ status: 202, body: { ...idle, state: "installing", step: "Downloading the small speech model (about 486 MB)..." } }),
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);

    renderWithClient(<SystemCheckPage />);
    expect(await screen.findByText("4 audio and video file(s) are waiting to be transcribed.")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledWith(expect.stringContaining("about 566 MB")));
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Install" }));
    expect(await screen.findByText(/Downloading the small speech model/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Installing/ })).toBeTruthy();
  });

  it("offers an Install button for local AI on the sorting module", async () => {
    const report = {
      checked_at: "2026-12-13T10:00:00Z",
      computer: { os: "Windows 11", cpu_threads: 16, ram_gb: 15.3, graphics: null, graphics_note: "None", local_ai_on: true },
      models: { folder: "C:\\Apps\\solid-engine\\.solid_models", size_mb: 0 },
      found: [],
      search_index: { model: "intfloat/multilingual-e5-small", ready: 0, total: 0 },
      waiting_to_read: 0,
      waiting_to_transcribe: 0,
      modules: [
        { key: "sorting", name: "Sorting files", level: "reduced", now: "Your rules first. All files: quick guess from the file name; private files never go to the cloud. unsure files wait in the Inbox.", why: "No cloud AI key. Local AI (Ollama) is not running.", improve: ["Click Install to set up local AI (about 2.9 GB: Ollama and the qwen2.5:3b model). It runs on this computer only."], addon: "local_ai" },
      ],
    };
    const idle = { key: "local_ai", label: "Local AI (private file sorting)", ready: false, download_mb: 2900, downloads: ["Ollama (the local AI runner)", "the qwen2.5:3b model"], state: "idle", step: "", error: null };
    const calls = mockFetchRoutes({
      "GET /api/system/check": () => report,
      "GET /api/system/addons/local_ai": () => idle,
      "POST /api/system/addons/local_ai/install": () => ({ status: 202, body: { ...idle, state: "installing", step: "Downloading qwen2.5:3b: pulling 40%" } }),
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);

    renderWithClient(<SystemCheckPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledWith(expect.stringContaining("about 2900 MB")));
    expect(await screen.findByText(/pulling 40%/)).toBeTruthy();
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/system/addons/local_ai/install")).toBe(true);
  });

  it("keeps the install progress when the first answer about the add-on arrives late", async () => {
    const idle = { key: "local_ai", label: "Local AI", ready: false, download_mb: 2900, downloads: ["Ollama"], state: "idle", step: "", error: null };
    let answerFirst: () => void = () => undefined;
    let asked = 0;
    const calls = mockFetchRoutes({
      "GET /api/system/addons/local_ai": () => {
        asked += 1;
        if (asked > 1) return idle;
        return new Promise((resolve) => {
          answerFirst = () => resolve(idle);
        });
      },
      "POST /api/system/addons/local_ai/install": () => ({ status: 202, body: { ...idle, state: "installing", step: "pulling 40%" } }),
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);

    renderWithClient(<AddonInstallButton addon="local_ai" onInstalled={() => undefined} />);
    await waitFor(() => expect(calls.length).toBe(1)); // the question asked when the button appears
    fireEvent.click(screen.getByRole("button", { name: "Install" }));
    expect(await screen.findByText("pulling 40%")).toBeTruthy();
    await act(async () => answerFirst());

    expect(screen.getByText("pulling 40%")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Installing..." })).toBeTruthy();
  });

  it("starts one install when Install is clicked twice before the answer", async () => {
    const idle = { key: "local_ai", label: "Local AI", ready: false, download_mb: 2900, downloads: ["Ollama"], state: "idle", step: "", error: null };
    const calls = mockFetchRoutes({
      "GET /api/system/addons/local_ai": () => idle,
      "POST /api/system/addons/local_ai/install": () => ({ status: 202, body: { ...idle, state: "installing", step: "pulling 40%" } }),
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);

    renderWithClient(<AddonInstallButton addon="local_ai" onInstalled={() => undefined} />);
    await waitFor(() => expect(calls.length).toBe(1));
    const button = screen.getByRole("button", { name: "Install" });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(await screen.findByText("pulling 40%")).toBeTruthy();

    expect(confirm).toHaveBeenCalledTimes(1);
    expect(calls.filter((c) => c.method === "POST").length).toBe(1);
  });

  it("asks every few seconds while installing and says once when it is done", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const idle = { key: "local_ai", label: "Local AI", ready: false, download_mb: 2900, downloads: ["Ollama"], state: "idle", step: "", error: null };
    let now = idle;
    const calls = mockFetchRoutes({
      "GET /api/system/addons/local_ai": () => now,
      "POST /api/system/addons/local_ai/install": () => {
        now = { ...idle, state: "installing", step: "pulling 40%" };
        return { status: 202, body: now };
      },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const installed = vi.fn();

    renderWithClient(<AddonInstallButton addon="local_ai" onInstalled={installed} />);
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    expect(await screen.findByText("pulling 40%")).toBeTruthy();
    now = { ...idle, ready: true, state: "done", step: "Installed." };
    await act(() => vi.advanceTimersByTimeAsync(3000));
    await waitFor(() => expect(installed).toHaveBeenCalledTimes(1));

    const asked = calls.length;
    await act(() => vi.advanceTimersByTimeAsync(10000));
    expect(calls.length).toBe(asked); // nothing left to ask about
    expect(installed).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });

  it("says models are missing and lets a running download be stopped", async () => {
    const idle = { key: "gpu", label: "GPU", ready: false, download_mb: 3050, downloads: ["the models"], note: "Models missing, press Install.", state: "idle", step: "", error: null };
    let now: Record<string, unknown> = idle;
    const calls = mockFetchRoutes({
      "GET /api/system/addons/gpu": () => now,
      "POST /api/system/addons/gpu/install": () => {
        now = { ...idle, state: "installing", step: "Downloading the models: 10 of about 750 MB" };
        return { status: 202, body: now };
      },
      "POST /api/system/addons/gpu/stop": () => {
        now = { ...idle, state: "failed", error: "Stopped. Press Install to go on." };
        return now;
      },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);

    renderWithClient(<GpuModelsNotice onInstalled={() => undefined} />);
    expect(await screen.findByText("Models missing, press Install.")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    expect(await screen.findByText(/10 of about 750 MB/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));

    expect(await screen.findByText("Stopped. Press Install to go on.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/stop"))).toBe(true);
  });

  it("shows the GPU Install button when an NVIDIA GPU lacks CUDA", async () => {
    const report = {
      checked_at: "2026-12-13T10:00:00Z",
      computer: {
        os: "Windows 11",
        cpu_threads: 16,
        ram_gb: 16,
        graphics: "NVIDIA Test GPU",
        graphics_note: "NVIDIA Test GPU (8 GB) found, but the GPU add-on (PyTorch with CUDA) is not installed.",
        local_ai_on: true,
        nvidia_gpu: true,
        nvidia_vram_gb: 8,
        cuda_ready: false,
        gpu_addon_recommended: true,
      },
      models: { folder: "C:\\Apps\\solid-engine\\.solid_models", size_mb: 0 },
      found: [],
      search_index: { model: null, ready: 0, total: 0 },
      waiting_to_read: 0,
      waiting_to_transcribe: 0,
      modules: [],
      recommendations: [],
    };
    const gpuAddon = {
      key: "gpu",
      label: "NVIDIA GPU acceleration",
      ready: false,
      download_mb: 2850,
      downloads: ["PyTorch with CUDA 12.4", "GPU search & scan add-ons (BGE-M3 & Docling)"],
      state: "idle",
      step: "",
      error: null,
    };
    const calls = mockFetchRoutes({
      "GET /api/system/check": () => report,
      "GET /api/system/addons/gpu": () => gpuAddon,
      "POST /api/system/addons/gpu/install": () => ({
        status: 202,
        body: { ...gpuAddon, state: "installing", step: "Downloading PyTorch with CUDA 12.4 (about 2500 MB)..." },
      }),
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);

    renderWithClient(<SystemCheckPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledWith(expect.stringContaining("about 2850 MB")));
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/system/addons/gpu/install")).toBe(true);
  });
});

describe("SetupGuideCard", () => {
  it("renders tailored recommendations, navigates to backups, and can be dismissed", async () => {
    window.sessionStorage.clear();
    const onNavigate = vi.fn();
    mockFetchRoutes({
      "GET /api/system/check": () => ({
        checked_at: "2026-12-13T10:00:00Z",
        computer: { os: "Windows 11", cpu_threads: 16, ram_gb: 16, graphics: "NVIDIA Test GPU", graphics_note: "", local_ai_on: true },
        models: { folder: "", size_mb: 0 },
        found: [],
        search_index: { model: null, ready: 0, total: 0 },
        waiting_to_read: 0,
        waiting_to_transcribe: 0,
        modules: [],
        recommendations: [
          { id: "gpu", title: "Enable NVIDIA Test GPU acceleration", detail: "Install GPU add-on.", addon: "gpu", tab: "system" },
          { id: "backups", title: "Choose a backup folder", detail: "Pick a folder.", addon: null, tab: "backups" },
        ],
      }),
      "GET /api/system/addons/gpu": () => ({
        key: "gpu",
        label: "GPU",
        ready: false,
        download_mb: 2850,
        downloads: ["PyTorch with CUDA 12.4"],
        state: "idle",
        step: "",
        error: null,
      }),
    });

    renderWithClient(<SetupGuideCard onNavigate={onNavigate} />);
    await screen.findByText("Recommended Setup for This PC");
    expect(screen.getByText("Enable NVIDIA Test GPU acceleration")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Choose backup folder/i }));
    expect(onNavigate).toHaveBeenCalledWith("backups");

    fireEvent.click(screen.getByRole("button", { name: "Dismiss setup guide" }));
    expect(screen.queryByText("Recommended Setup for This PC")).toBeNull();
  });

  it("renders nothing when all setup steps are complete", async () => {
    window.sessionStorage.clear();
    mockFetchRoutes({
      "GET /api/system/check": () => ({
        checked_at: "2026-12-13T10:00:00Z",
        computer: { os: "Windows 11", cpu_threads: 8, ram_gb: 16, graphics: null, graphics_note: "", local_ai_on: true },
        models: { folder: "", size_mb: 0 },
        found: [],
        search_index: { model: null, ready: 0, total: 0 },
        waiting_to_read: 0,
        waiting_to_transcribe: 0,
        modules: [],
        recommendations: [],
      }),
    });
    const { container } = renderWithClient(<SetupGuideCard />);
    await waitFor(() => expect(container.textContent).toBe(""));
  });
});

describe("StopAppButton", () => {
  it("stops the app after confirmation and says so", async () => {
    const calls = mockFetchRoutes({
      "GET /api/system/stop": () => ({ available: true }),
      "POST /api/system/stop": () => ({ status: 202, body: { status: "stopping" } }),
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);

    renderWithClient(<StopAppButton />);
    const button = await screen.findByRole("button", { name: "Stop app" });
    fireEvent.click(button);
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    confirm.mockReturnValue(true);
    fireEvent.click(button);
    await screen.findByText("Solid Engine has stopped");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/system/stop")).toBe(true);
  });

  it("is hidden when the app was not started by the launcher", async () => {
    const calls = mockFetchRoutes({ "GET /api/system/stop": () => ({ available: false }) });
    renderWithClient(<StopAppButton />);
    await waitFor(() => expect(calls.length).toBe(1));
    expect(screen.queryByRole("button", { name: "Stop app" })).toBeNull();
  });
});

describe("DrivesPage workflows", () => {
  it("verifies SHA-256, confirms safe eject, and reconnects offline drives", async () => {
    const volumes = [
      {
        id: "vol-c",
        mount_point: "C:\\",
        label: "System NVMe",
        kind: "FIXED",
        fs_type: "NTFS",
        total_bytes: 500_000_000_000,
        used_bytes: 200_000_000_000,
        is_online: true,
        last_seen_at: "2026-12-12T10:00:00Z",
        paused_root_ids: [],
        last_verify: {},
      },
      {
        id: "vol-e",
        mount_point: "E:\\",
        label: "Archive USB",
        kind: "REMOVABLE",
        fs_type: "exFAT",
        total_bytes: 2_000_000_000_000,
        used_bytes: 500_000_000_000,
        is_online: true,
        last_seen_at: "2026-12-12T10:00:00Z",
        paused_root_ids: [],
        last_verify: {},
      },
      {
        id: "vol-f",
        mount_point: "F:\\",
        label: "Cold Backup",
        kind: "REMOVABLE",
        fs_type: "NTFS",
        total_bytes: 4_000_000_000_000,
        used_bytes: 1_000_000_000_000,
        is_online: false,
        last_seen_at: "2026-12-10T10:00:00Z",
        paused_root_ids: ["root-f"],
        last_verify: {},
      },
    ];

    const calls = mockFetchRoutes({
      "GET /api/drives": () => volumes,
      "GET /api/drives/vol-c": () => ({ ...volumes[0], roots: [] }),
      "GET /api/drives/vol-e": () => ({ ...volumes[1], roots: [] }),
      "GET /api/drives/vol-f": () => ({ ...volumes[2], roots: [] }),
      "POST /api/drives/vol-e/verify": () => ({ status: "queued", job_id: "job-1" }),
      "POST /api/drives/vol-e/eject": () => ({
        ejected: true,
        message: "Archive USB paused and ready to unplug.",
        paused_roots: [],
      }),
      "POST /api/drives/vol-f/reconnect": () => ({
        online: true,
        resumed_roots: ["root-f"],
        message: "Cold Backup reconnected.",
      }),
    });

    const confirmSpy = vi.spyOn(window, "confirm");
    renderWithClient(<DrivesPage />);

    fireEvent.click(await screen.findByRole("button", { name: /Archive USB/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Verify SHA-256/i }));
    await screen.findByText("Integrity check queued. Results appear here when it finishes.");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/drives/vol-e/verify")).toBe(true);

    confirmSpy.mockReturnValueOnce(false);
    fireEvent.click(screen.getByRole("button", { name: /Safe Eject/i }));
    expect(calls.some((c) => c.url === "/api/drives/vol-e/eject")).toBe(false);

    confirmSpy.mockReturnValueOnce(true);
    fireEvent.click(screen.getByRole("button", { name: /Safe Eject/i }));
    await screen.findByText("Archive USB paused and ready to unplug.");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/drives/vol-e/eject")).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /Cold Backup/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Mount \/ Reconnect/i }));
    await screen.findByText("Cold Backup reconnected.");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/drives/vol-f/reconnect")).toBe(true);
  });

  it("keeps the drives on screen and says they may be old when a refresh fails", async () => {
    const volume = {
      id: "vol-c",
      mount_point: "C:\\",
      label: "System NVMe",
      kind: "FIXED",
      fs_type: "NTFS",
      total_bytes: 500_000_000_000,
      used_bytes: 200_000_000_000,
      is_online: true,
      last_seen_at: "2026-12-12T10:00:00Z",
      paused_root_ids: [],
      last_verify: {},
    };
    mockFetchRoutes({
      "GET /api/drives": () => [volume],
      "GET /api/drives?refresh=true": () => ({ status: 503, body: { detail: "The app is not running." } }),
      "GET /api/drives/vol-c": () => ({ ...volume, roots: [] }),
    });

    renderWithClient(<DrivesPage />);
    await screen.findByRole("heading", { name: "System NVMe" });
    expect(screen.queryByRole("alert")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Rescan Drives/i }));
    expect((await screen.findByRole("alert")).textContent).toContain("What you see may be old.");
    expect(screen.getByRole("heading", { name: "System NVMe" })).toBeTruthy();
  });

  const drive = (id: string, label: string) => ({
    id,
    mount_point: `${id}:`,
    label,
    kind: "REMOVABLE",
    fs_type: "NTFS",
    total_bytes: 1000,
    used_bytes: 100,
    is_online: true,
    last_seen_at: "2026-12-12T10:00:00Z",
    paused_root_ids: [],
    last_verify: {},
  });

  it("keeps an action's message when only the refresh after it fails", async () => {
    const usb = drive("usb", "Archive USB");
    mockFetchRoutes({
      "GET /api/drives": () => [usb],
      "GET /api/drives?refresh=true": () => ({ status: 503, body: { detail: "The app is not running." } }),
      "GET /api/drives/usb": () => ({ ...usb, roots: [] }),
      "POST /api/drives/usb/eject": () => ({ ejected: true, message: "It is safe to unplug.", paused_roots: [] }),
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);

    renderWithClient(<DrivesPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Safe Eject/i }));
    expect((await screen.findByRole("alert")).textContent).toContain("may be old");
    expect(screen.getByText("It is safe to unplug.")).toBeTruthy();
  });

  it("does not act on the drive shown while another one is loading", async () => {
    const first = drive("first", "First USB");
    const second = drive("second", "Second USB");
    mockFetchRoutes({
      "GET /api/drives": () => [first, second],
      "GET /api/drives/first": () => ({ ...first, roots: [] }),
      "GET /api/drives/second": () => new Promise(() => {}), // never arrives
    });

    renderWithClient(<DrivesPage />);
    const eject = await screen.findByRole("button", { name: /Safe Eject/i });
    expect((eject as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: /Second USB/i }));
    await waitFor(() => expect((eject as HTMLButtonElement).disabled).toBe(true));
    expect((screen.getByRole("button", { name: /Verify SHA-256/i }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("offers to resume watching on a connected drive whose folders were left paused", async () => {
    const usb = { ...drive("usb", "Archive USB"), paused_root_ids: ["root-1"] };
    const calls = mockFetchRoutes({
      "GET /api/drives": () => [usb],
      "GET /api/drives/usb": () => ({ ...usb, roots: [] }),
      "POST /api/drives/usb/reconnect": () => ({ online: true, resumed_roots: ["root-1"], message: "Drive is connected." }),
    });

    renderWithClient(<DrivesPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Resume watching/i }));
    await screen.findByText("Drive is connected.");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/drives/usb/reconnect")).toBe(true);
    expect(screen.queryByRole("button", { name: /Mount \/ Reconnect/i })).toBeNull();
  });
});

describe("GpuPipelinePage workflows", () => {
  it("updates spend cap and idle unload, loads VLM, pauses GPU queue, and toggles CPU mode", async () => {
    let capVal = 2;
    let idleVal = 120;
    let localGpu = true;
    let vlmLoaded = false;
    let queuePaused = false;

    const calls = mockFetchRoutes({
      "GET /api/gpu/status": () => ({
        enabled: localGpu,
        cuda_available: localGpu,
        device_name: localGpu ? "Test GPU" : "CPU fallback",
        vram_used_mb: localGpu ? 1500 : 0,
        vram_total_mb: localGpu ? 8192 : 0,
        loaded_models: localGpu ? ["BAAI/bge-m3"] : [],
      }),
      "GET /api/gpu/vlm": () => ({
        reachable: localGpu,
        model: "qwen2.5vl:7b",
        loaded: localGpu && vlmLoaded,
        disabled: !localGpu,
        size_vram_bytes: localGpu && vlmLoaded ? 4_000_000_000 : 0,
        expires_at: null,
      }),
      "GET /api/gpu/jobs": () => ({
        available: true,
        paused: queuePaused,
        queued: [],
        running: [],
        recent: [],
      }),
      "GET /api/settings/runtime": () => ({
        daily_api_spend_cap_usd: {
          value: capVal,
          default: 2,
          overridden: capVal !== 2,
          min: 0,
          max: 50,
          description: "Daily cap",
        },
        gpu_idle_unload_seconds: {
          value: idleVal,
          default: 120,
          overridden: idleVal !== 120,
          min: 30,
          max: 3600,
          description: "Idle unload",
        },
        enable_local_gpu: {
          value: localGpu,
          default: true,
          overridden: !localGpu,
          min: null,
          max: null,
          description: "Local GPU mode",
        },
      }),
      "GET /api/usage/breakdown": () => ({
        today_spend_usd: 0.25,
        daily_cap_usd: capVal,
        providers: [{ provider: "deepseek", calls: 4, cost_usd: 0.25 }],
        smart_rule_hits_total: 12,
      }),
      "GET /api/roots": () => [],
      "PATCH /api/settings/runtime": (call) => {
        const payload = call.body as { values: Record<string, number | boolean | null> };
        if (typeof payload.values.daily_api_spend_cap_usd === "number") {
          capVal = payload.values.daily_api_spend_cap_usd;
        }
        if (typeof payload.values.gpu_idle_unload_seconds === "number") {
          idleVal = payload.values.gpu_idle_unload_seconds;
        }
        if (typeof payload.values.enable_local_gpu === "boolean") {
          localGpu = payload.values.enable_local_gpu;
        }
        return {};
      },
      "POST /api/gpu/vlm/load": () => {
        vlmLoaded = true;
        return {
          reachable: true,
          model: "qwen2.5vl:7b",
          loaded: true,
        };
      },
      "POST /api/gpu/queue": (call) => {
        const payload = call.body as { paused: boolean };
        queuePaused = payload.paused;
        return { paused: queuePaused };
      },
    });

    renderWithClient(<GpuPipelinePage />);

    await screen.findByText("qwen2.5vl:7b");

    fireEvent.click(screen.getByRole("button", { name: "$5" }));
    await screen.findByText("Daily cloud AI cap set to $5.");
    expect(
      calls.some(
        (c) =>
          c.method === "PATCH" &&
          c.url === "/api/settings/runtime" &&
          JSON.stringify(c.body) === JSON.stringify({ values: { daily_api_spend_cap_usd: 5 } })
      )
    ).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "60s" }));
    await screen.findByText("Idle models now unload after 60s.");
    expect(
      calls.some(
        (c) =>
          c.method === "PATCH" &&
          c.url === "/api/settings/runtime" &&
          JSON.stringify(c.body) === JSON.stringify({ values: { gpu_idle_unload_seconds: 60 } })
      )
    ).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /Load/i }));
    await screen.findByText("Vision model loaded.");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/gpu/vlm/load")).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /Pause/i }));
    await screen.findByText("GPU queue paused. New jobs wait until you resume.");
    const queueCall = calls.find((c) => c.url === "/api/gpu/queue");
    expect(queueCall?.body).toEqual({ paused: true });

    fireEvent.click(screen.getByRole("button", { name: /Switch to CPU \+ Cloud Mode/i }));
    await screen.findByText("Switched to CPU + Cloud API mode.");
    await screen.findByText("CPU + Cloud API Mode");
    expect(screen.queryByText("Ollama is not reachable")).toBeNull();
    expect(
      calls.some(
        (c) =>
          c.method === "PATCH" &&
          c.url === "/api/settings/runtime" &&
          JSON.stringify(c.body) === JSON.stringify({ values: { enable_local_gpu: false } })
      )
    ).toBe(true);
  });

  it("shows processor-only compute and active local text model without fake 8 GB VRAM", async () => {
    let loaded = false;
    mockFetchRoutes({
      "GET /api/gpu/status": () => ({
        enabled: true,
        cuda_available: false,
        device_name: "CPU fallback",
        vram_used_mb: 0,
        vram_total_mb: 0,
        loaded_models: [],
      }),
      "GET /api/gpu/vlm": () => ({
        reachable: true,
        model: "qwen2.5:3b",
        loaded,
        size_vram_bytes: 0,
        expires_at: null,
      }),
      "GET /api/gpu/jobs": () => ({ available: true, paused: false, queued: [], running: [], recent: [] }),
      "GET /api/settings/runtime": () => ({
        daily_api_spend_cap_usd: { value: 2, default: 2, overridden: false, min: 0, max: 50, description: "Cap" },
        gpu_idle_unload_seconds: { value: 120, default: 120, overridden: false, min: 30, max: 3600, description: "Idle" },
        enable_local_gpu: { value: true, default: true, overridden: false, min: null, max: null, description: "Local AI" },
      }),
      "GET /api/usage/breakdown": () => ({
        today_spend_usd: 0,
        daily_cap_usd: 2,
        providers: [],
        smart_rule_hits_total: 0,
      }),
      "GET /api/roots": () => [],
      "POST /api/gpu/vlm/load": () => {
        loaded = true;
        return { reachable: true, model: "qwen2.5:3b", loaded: true };
      },
    });

    renderWithClient(<GpuPipelinePage />);

    await screen.findByText("qwen2.5:3b");
    expect(screen.getByText("Processor only")).toBeTruthy();
    expect(screen.queryByText(/8\.0 GB/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Load/i }));
    await screen.findByText("Local AI model loaded.");
  });
});

describe("BackupsPage workflows", () => {
  it("toggles schedule, runs restore drill, and triggers full snapshot", async () => {
    let scheduleEnabled = true;

    const calls = mockFetchRoutes({
      "GET /api/backup/status": () => ({
        configured_target: "D:\\SolidBackups",
        restic_repository_configured: false,
        available_tools: { restic: false, rclone: false },
      }),
      "GET /api/backup/schedules": () => [
        {
          id: "sched-full",
          name: "Nightly Full Backup",
          kind: "FULL_BACKUP",
          cadence: "DAILY",
          hour: 4,
          minute: 0,
          weekday: 6,
          enabled: scheduleEnabled,
          last_run_at: null,
          last_status: null,
          next_run_at: "2026-12-13T04:00:00Z",
        },
      ],
      "GET /api/backup/snapshots": () => [
        {
          id: "snap-1",
          action_type: "BACKUP_SNAPSHOT",
          created_at: "2026-12-12T04:00:00Z",
          destination: "D:\\SolidBackups\\snap-1",
          sha256: "1234567890abcdef",
          size_bytes: 102400,
          status: "ok",
          snapshot_id: "snap0001",
          projects: ["Alpha"],
          restore_test: null,
        },
      ],
      "PATCH /api/backup/schedules/sched-full": (call) => {
        const body = call.body as { enabled: boolean };
        scheduleEnabled = body.enabled;
        return {
          id: "sched-full",
          name: "Nightly Full Backup",
          kind: "FULL_BACKUP",
          cadence: "DAILY",
          hour: 4,
          minute: 0,
          weekday: 6,
          enabled: scheduleEnabled,
          last_run_at: null,
          last_status: null,
          next_run_at: null,
        };
      },
      "POST /api/backup/snapshots/snap-1/restore-test": () => ({
        passed: true,
        checks: [{ check: "restore_into_check_database", ok: true, detail: "restored" }],
        tested_at: "2026-12-12T10:15:00Z",
      }),
      "POST /api/backup/schedules/sched-full/run": () => ({ status: "ok" }),
    });

    renderWithClient(<BackupsPage />);

    const activeBtn = await screen.findByRole("button", { name: "ACTIVE" });
    fireEvent.click(activeBtn);
    await screen.findByText("Nightly Full Backup paused.");
    const patchCall = calls.find((c) => c.method === "PATCH" && c.url === "/api/backup/schedules/sched-full");
    expect(patchCall?.body).toEqual({ enabled: false });

    fireEvent.click(screen.getByRole("button", { name: /Test Restore/i }));
    await screen.findByText(
      "Restore test passed: the database copy was restored into a check database. The copied files were not tested."
    );
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/backup/snapshots/snap-1/restore-test")).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /Run Full Snapshot/i }));
    await screen.findByText("Full snapshot finished: ok.");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/backup/schedules/sched-full/run")).toBe(true);
  });
});

describe("BackupsPage backup place", () => {
  const baseStatus = {
    configured_target: null as string | null,
    restic_repository_configured: false,
    available_tools: { restic: true, rclone: false },
    method: { method: "off", label: "Off: choose a backup folder", keeps_versions: false, encrypted: false, reason: "x" },
    restic_set_up: false,
    keep_db_copies: 14,
    sizes: {
      database: { count: 14, bytes: 2254857830 },
      files: { bytes: null, reason: "No backup place." },
    },
    plain_copies_in_cloud: ["E:\\Backups\\roots\\taxes-1a2b"],
  };
  const emptyLists = {
    "GET /api/backup/schedules": () => [],
    "GET /api/backup/snapshots": () => [],
    "GET /api/backup/target/suggestions": () => ({
      drives: [{ path: "E:\\", label: "USB", removable: true, free_bytes: 5e9, total_bytes: 8e9 }],
      cloud_folders: [{ name: "OneDrive", path: "C:\\Users\\a\\OneDrive" }],
    }),
  };

  it("saves the backup folder, shows the reason on a 422, and shows sizes and older plain copies", async () => {
    let saved = false;
    const calls = mockFetchRoutes({
      ...emptyLists,
      "GET /api/backup/status": () => ({ ...baseStatus, configured_target: saved ? "E:\\Backups" : null }),
      "PATCH /api/backup/target": (call) => {
        const body = call.body as { path: string };
        if (body.path === "bad") return { status: 422, body: { detail: "That folder does not exist." } };
        saved = true;
        return { configured_target: body.path };
      },
    });
    renderWithClient(<BackupsPage />);
    await screen.findByText(/Database copies: 14, 2\.1 GB/);
    expect(screen.getByText(/How backups run: Off/)).toBeTruthy();
    expect(screen.getByText(/Earlier backups left unencrypted copies/)).toBeTruthy();

    fireEvent.click(await screen.findByRole("button", { name: /USB \(E:\\\)/ }));
    expect((screen.getByLabelText("Backup folder") as HTMLInputElement).value).toBe("E:\\");

    fireEvent.change(screen.getByLabelText("Backup folder"), { target: { value: "bad" } });
    fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
    await screen.findByText("That folder does not exist.");

    fireEvent.change(screen.getByLabelText("Backup folder"), { target: { value: "E:\\Backups" } });
    fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
    await screen.findByText("Backup folder saved.");
    const patches = calls.filter((c) => c.method === "PATCH" && c.url === "/api/backup/target");
    expect(patches[patches.length - 1]?.body).toEqual({ path: "E:\\Backups" });
  });

  it("saves how many database copies to keep", async () => {
    const calls = mockFetchRoutes({
      ...emptyLists,
      "GET /api/backup/status": () => baseStatus,
      "PATCH /api/backup/settings": () => ({ keep_db_copies: 30 }),
    });
    renderWithClient(<BackupsPage />);
    const input = (await screen.findByLabelText("Database copies to keep")) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "30" } });
    fireEvent.click(screen.getByRole("button", { name: "Save copies to keep" }));
    await screen.findByText("Keeping 30 database copies.");
    expect(calls.find((c) => c.url === "/api/backup/settings")?.body).toEqual({ keep_db_copies: 30 });
  });

  it("shows the recovery key once and needs the written-down checkbox before closing", async () => {
    mockFetchRoutes({
      ...emptyLists,
      "GET /api/backup/status": () => ({ ...baseStatus, configured_target: "E:\\Backups" }),
      "POST /api/backup/restic/setup": () => ({
        repository: "E:\\Backups\\solid-engine-restic",
        recovery_key: "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE-FFFFF",
        message: "ok",
      }),
    });
    renderWithClient(<BackupsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Set up versioned backups" }));
    await screen.findByText("AAAAA-BBBBB-CCCCC-DDDDD-EEEEE-FFFFF");
    const close = screen.getByRole("button", { name: "Close" }) as HTMLButtonElement;
    expect(close.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("I have written it down"));
    expect(close.disabled).toBe(false);
    fireEvent.click(close);
    await waitFor(() => expect(screen.queryByText("AAAAA-BBBBB-CCCCC-DDDDD-EEEEE-FFFFF")).toBeNull());
  });
});

describe("ApiKeysCard", () => {
  it("displays status, tests a key, saves a key, and clears a saved key", async () => {
    let savedAnthropic = false;
    const calls = mockFetchRoutes({
      "GET /api/settings/api-keys": () => ({
        anthropic: {
          configured: savedAnthropic,
          source: savedAnthropic ? "secret_store" : "none",
          masked: savedAnthropic ? "sk-a••••9999" : null,
          model: "claude-haiku-5-5",
        },
        deepseek: {
          configured: true,
          source: "env",
          masked: "sk-d••••5678",
          model: "deepseek-chat",
        },
      }),
      "POST /api/settings/api-keys/test": () => ({
        ok: true,
        provider: "anthropic",
        status_code: 200,
        configured_model: "claude-haiku-5-5",
        model_available: true,
        available_models: ["claude-haiku-5-5"],
        message: "Connected. Model claude-haiku-5-5 is available.",
      }),
      "PATCH /api/settings/api-keys": (call) => {
        const body = call.body as { anthropic?: string | null };
        savedAnthropic = Boolean(body.anthropic);
        return {
          anthropic: {
            configured: savedAnthropic,
            source: savedAnthropic ? "secret_store" : "none",
            masked: savedAnthropic ? "sk-a••••9999" : null,
            model: "claude-haiku-5-5",
          },
          deepseek: {
            configured: true,
            source: "env",
            masked: "sk-d••••5678",
            model: "deepseek-chat",
          },
        };
      },
    });

    renderWithClient(<ApiKeysCard />);
    await screen.findByText("From .env");
    expect(screen.getByText("Key: sk-d••••5678")).toBeTruthy();

    const input = screen.getByLabelText("Anthropic (Claude Haiku) API key") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "sk-ant-test-9999" } });

    fireEvent.click(screen.getAllByRole("button", { name: "Test" })[0]);
    await screen.findByText("Connected. Model claude-haiku-5-5 is available.");

    fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
    await screen.findByText("Saved Anthropic key securely on this computer.");
    expect(screen.getByText("Saved in app")).toBeTruthy();
    expect(calls.some((c) => c.method === "PATCH" && c.url === "/api/settings/api-keys")).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Clear saved Anthropic (Claude Haiku) key" }));
    await screen.findByText("Cleared saved Anthropic key.");
    expect(screen.getByText("Not set")).toBeTruthy();
  });
});
