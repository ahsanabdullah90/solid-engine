import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import FileMap from "../components/FileMap";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const show = () => {
  vi.spyOn(api, "listRoots").mockResolvedValue([
    { id: "q", name: "Quiet", local_only: true, is_intake: false },
    { id: "d", name: "Docs", local_only: false, is_intake: false },
  ] as never);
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
});
