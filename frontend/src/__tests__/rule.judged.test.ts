import { expect, it } from "vitest";

import { oftenWrong } from "../pages/InboxAuditPage";

it("advises only from 3 wrong that are at least a quarter of the judged", () => {
  expect(oftenWrong({ right_count: 0, wrong_count: 2 })).toBe(false);
  expect(oftenWrong({ right_count: 9, wrong_count: 3 })).toBe(true);
  expect(oftenWrong({ right_count: 10, wrong_count: 3 })).toBe(false);
  expect(oftenWrong({ right_count: 200, wrong_count: 3 })).toBe(false);
});
