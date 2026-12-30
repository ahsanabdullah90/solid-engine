import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import FileMap from "../components/FileMap";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const show = (maps: Awaited<ReturnType<typeof api.importedMaps>>["maps"] = []) => {
  vi.spyOn(api, "listRoots").mockResolvedValue([
    { id: "q", name: "Quiet", local_only: true, is_intake: false },
    { id: "d", name: "Docs", local_only: false, is_intake: false },
  ] as never);
  vi.spyOn(api, "importedMaps").mockResolvedValue({ maps, reading: null });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <FileMap />
    </QueryClientProvider>,
  );
};

describe("the map of files", () => {
  it("says where a file was last seen and that its drive is away", async () => {
    vi.spyOn(api, "searchFileMap").mockResolvedValue({
      more: false,
      hits: [
        {
          pc: null,
          as_of: null,
          name: "report.pdf",
          folder: "Docs",
          inside: "a/report.pdf",
          size_bytes: 1,
          drive: "Archive",
          drive_connected: false,
          drive_seen_at: "2026-01-02T00:00:00Z",
          seen_at: "2026-01-02T00:00:00Z",
          missing_since: null,
          private: false,
        },
      ],
    });
    show();
    fireEvent.change(screen.getByLabelText("Part of the file name"), { target: { value: "rep" } });
    fireEvent.click(screen.getByRole("button", { name: "Find" }));
    expect(await screen.findByText(/not connected \(last seen/)).toBeTruthy();
  });

  it("puts nothing private in a map unless it is ticked, each time", async () => {
    const write = vi.spyOn(api, "exportFileMap").mockResolvedValue({
      path: "D:\\Out\\map.jsonl.gz",
      files: 3,
      left_out: { private_folder: 2, private_file: 0, unsafe_name: 0, over_limit: 0 },
    });
    show();
    const box = (await screen.findByRole("checkbox", { name: /private folder "Quiet"/ })) as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(screen.queryByRole("checkbox", { name: /"Docs"/ })).toBeNull();
    fireEvent.click(box);
    expect(screen.getByText(/Names in this folder will stand/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Folder to write the map into"), { target: { value: "D:\\Out" } });
    fireEvent.click(screen.getByRole("button", { name: "Write the map" }));
    await waitFor(() => expect(write).toHaveBeenCalledWith("D:\\Out", ["q"], false));
    expect(await screen.findByText(/2 in private folders/)).toBeTruthy();
    expect(box.checked).toBe(false);
  });

  it("asks before replacing a map, and reads it only on a yes", async () => {
    const read = vi
      .spyOn(api, "readMap")
      .mockResolvedValueOnce({ started: false, ask: "replace", question: "A map of laptop is here. Replace it?" })
      .mockResolvedValue({ started: true });
    show();
    const file = new File(["x"], "map.jsonl.gz");
    fireEvent.change(screen.getByLabelText("Map file"), { target: { files: [file] } });
    expect(await screen.findByText(/Replace it\?/)).toBeTruthy();
    expect(read).toHaveBeenLastCalledWith(file, false, false);
    fireEvent.click(screen.getByRole("button", { name: "Yes, read it" }));
    await waitFor(() => expect(read).toHaveBeenLastCalledWith(file, true, false));
  });

  it("says another computer's hit is from its map, and forgets a map only when confirmed", async () => {
    vi.spyOn(api, "searchFileMap").mockResolvedValue({
      more: false,
      hits: [
        {
          pc: "laptop",
          as_of: "2026-01-02T00:00:00Z",
          name: "tax.pdf",
          folder: "Papers",
          inside: "tax.pdf",
          size_bytes: 1,
          drive: null,
          drive_connected: null,
          drive_seen_at: null,
          seen_at: null,
          missing_since: null,
          private: true,
        },
      ],
    });
    const forget = vi.spyOn(api, "forgetMap").mockResolvedValue(undefined);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    show([{ id: "m1", pc: "laptop", written_at: "2026-01-02T00:00:00Z", imported_at: "2026-01-03T00:00:00Z", entries: 1 }]);
    fireEvent.change(screen.getByLabelText("Part of the file name"), { target: { value: "tax" } });
    fireEvent.click(screen.getByRole("button", { name: "Find" }));
    expect(await screen.findByText(/On laptop, as of .*Private/)).toBeTruthy();
    const button = await screen.findByRole("button", { name: "Forget the map of laptop" });
    fireEvent.click(button);
    expect(forget).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    fireEvent.click(button);
    await waitFor(() => expect(forget).toHaveBeenCalledWith("m1"));
  });
});
