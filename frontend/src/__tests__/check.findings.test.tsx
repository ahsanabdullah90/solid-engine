import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { CliAuditResult } from "../api/client";
import CheckFindings from "../components/CheckFindings";

const result = (
  mode: CliAuditResult["mode"],
  findings: unknown[],
  extra: Partial<CliAuditResult> = {}
): CliAuditResult => ({
  available: true,
  count: findings.length,
  findings: findings as CliAuditResult["findings"],
  mode,
  status: "ok",
  ...extra,
});

const damaged = (path: string) => ({
  kind: "broken_file",
  path,
  size: 2048,
  error: "Bad header",
});

const video = (path: string) => ({ path, size: 3145728, modified_date: 1 });

const group = (a: string, b: string) => ({
  kind: "similar_video_cluster",
  members: [video(a), video(b)],
});

const ending = (path: string) => ({
  kind: "bad_extension",
  path,
  current_extension: "png",
  proper_extensions: "jpg, jpeg",
});

const show = (value: CliAuditResult) => render(<CheckFindings result={value} />);
const rows = () => screen.queryAllByRole("listitem").map((row) => row.textContent);

afterEach(cleanup);

describe("CheckFindings", () => {
  it("lists a damaged file with path, size and reason", () => {
    const { container } = show(result("broken_files", [damaged("D:\\Work\\a.jpg")]));
    expect(screen.getByRole("heading").textContent).toBe("1 damaged file");
    expect(rows()).toEqual(["D:\\Work\\a.jpg2.0 KBReason: Bad header"]);
    expect(container.textContent).not.toContain("broken_file");
  });

  it("says damaged files in the plural", () => {
    show(result("broken_files", [damaged("a.jpg"), damaged("b.jpg"), damaged("c.jpg")]));
    expect(screen.getByRole("heading").textContent).toBe("3 damaged files");
  });

  it("lists a group of similar videos as its own list", () => {
    show(result("similar_videos", [group("a.mp4", "b.mp4")]));
    expect(screen.getByRole("heading").textContent).toBe("1 group of similar videos");
    const lists = screen.getAllByRole("list");
    expect(lists).toHaveLength(2);
    expect([...lists[1].children].map((row) => row.textContent)).toEqual([
      "a.mp43.0 MB",
      "b.mp43.0 MB",
    ]);
  });

  it("says groups of similar videos in the plural", () => {
    show(result("similar_videos", [group("a.mp4", "b.mp4"), group("c.mp4", "d.mp4")]));
    expect(screen.getByRole("heading").textContent).toBe("2 groups of similar videos");
    expect(screen.getAllByRole("list")).toHaveLength(3);
  });

  it("lists a wrong ending with what it is and what it should be", () => {
    show(result("bad_extensions", [ending("D:\\Work\\a.png")]));
    expect(screen.getByRole("heading").textContent).toBe(
      "1 file whose ending does not match its content"
    );
    expect(rows()).toEqual(["D:\\Work\\a.pngEnding now: png. Should be: jpg, jpeg"]);
  });

  it("says wrong endings in the plural", () => {
    show(result("bad_extensions", [ending("a.png"), ending("b.png")]));
    expect(screen.getByRole("heading").textContent).toBe(
      "2 files whose ending does not match their content"
    );
  });

  it("says when nothing was found", () => {
    show(result("broken_files", []));
    expect(screen.getByText("Nothing found.")).toBeTruthy();
    expect(screen.queryByRole("heading")).toBeNull();
  });

  it.each(["unavailable", "skipped", "failed"] as const)(
    "says the check did not run when it is %s, with the reason",
    (status) => {
      show(result("broken_files", [], { status, reason: "No folders to check." }));
      expect(screen.getByText("The check did not run. No folders to check.")).toBeTruthy();
      expect(screen.queryByText("Nothing found.")).toBeNull();
    }
  );

  it("says the check did not run without a reason", () => {
    const { container } = show(result("broken_files", [], { status: "failed", reason: null }));
    expect(container.textContent).toBe("The check did not run.");
  });

  it.each<[CliAuditResult["mode"], unknown, unknown[]]>([
    [
      "broken_files",
      damaged("good.jpg"),
      [
        null,
        "text",
        { ...damaged("x.jpg"), kind: "broken_files" },
        { ...damaged("x.jpg"), path: 5 },
        { ...damaged("x.jpg"), error: { code: 1 } },
        ending("x.png"),
      ],
    ],
    [
      "similar_videos",
      group("good.mp4", "also.mp4"),
      [
        { ...group("x.mp4", "y.mp4"), kind: "similar_video" },
        { kind: "similar_video_cluster", members: "x.mp4" },
        { kind: "similar_video_cluster", members: [video("x.mp4")] },
        { kind: "similar_video_cluster", members: [video("x.mp4"), null] },
        { kind: "similar_video_cluster", members: [video("x.mp4"), { size: 1 }] },
      ],
    ],
    [
      "bad_extensions",
      ending("good.png"),
      [
        { ...ending("x.png"), kind: "bad_extensions" },
        { ...ending("x.png"), path: "" },
        { ...ending("x.png"), current_extension: 3 },
        { ...ending("x.png"), proper_extensions: ["jpg"] },
        damaged("x.jpg"),
      ],
    ],
  ])("leaves out and counts unexpected shapes in %s", (mode, good, bad) => {
    const { container } = show(result(mode, [good, ...bad]));
    expect(container.textContent).toContain("good.");
    expect(container.textContent).not.toContain("x.");
    expect(
      screen.getByText(`${bad.length} findings could not be read and are not shown.`)
    ).toBeTruthy();
  });

  it("counts one left out finding, and does not say nothing was found", () => {
    show(result("broken_files", [{ kind: "other" }]));
    expect(screen.getByText("1 finding could not be read and is not shown.")).toBeTruthy();
    expect(screen.queryByText("Nothing found.")).toBeNull();
    expect(screen.queryByRole("heading")).toBeNull();
  });

  it.each([undefined, null, "2048", NaN])("does not show a size of %s", (size) => {
    show(result("broken_files", [{ ...damaged("a.jpg"), size }]));
    expect(rows()).toEqual(["a.jpgReason: Bad header"]);
  });

  const many = (n: number) => Array.from({ length: n }, (_, i) => damaged(`file${i}.jpg`));

  it("lists all of 100 findings", () => {
    show(result("broken_files", many(100)));
    expect(rows()).toHaveLength(100);
    expect(screen.queryByText(/not shown/)).toBeNull();
  });

  it("lists 100 of 101 findings and says one is not shown", () => {
    show(result("broken_files", many(101)));
    expect(screen.getByRole("heading").textContent).toBe("101 damaged files");
    expect(rows()).toHaveLength(100);
    expect(screen.getByText("1 more is not shown.")).toBeTruthy();
  });

  it("says how many are not shown in the plural", () => {
    show(result("broken_files", many(102)));
    expect(screen.getByText("2 more are not shown.")).toBeTruthy();
  });
});
