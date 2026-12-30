import { cleanup, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { api } from "../api/client";
import AccuracyPanel from "../components/AccuracyPanel";
import { renderWithClient } from "./testUtils";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

test("a percentage only from 20 answers, with their number, and unjudged files count neither way", async () => {
  vi.spyOn(api, "sortingAccuracy").mockResolvedValue({
    right: 30,
    wrong: 10,
    not_judged: 6,
    auto_limit: 0.85,
    methods: [
      { method: "claude", sure: true, right: 7, wrong: 2, not_judged: 2 },
      { method: "local_ai", sure: false, right: 0, wrong: 0, not_judged: 4 },
    ],
    projects: [{ project_id: "p1", name: "House", right: 1, wrong: 0, not_judged: 0 }],
  });

  renderWithClient(<AccuracyPanel />);

  expect(await screen.findByText("75% of 40 answers. 6 not judged.")).toBeTruthy();
  expect(screen.getByRole("row", { name: /Claude, sure enough to file.*7 right, 2 wrong/ })).toBeTruthy();
  expect(screen.getByRole("row", { name: /AI on this computer.*No answers yet/ })).toBeTruthy();
  expect(screen.getByRole("row", { name: /House.*1 right, 0 wrong\. Too few for a percentage\./ })).toBeTruthy();
});
