// The one journey every release must survive, on made-up files in a folder of its own:
// add the folder, see a file, approve a move, undo it, quarantine a copy and restore it, and
// approve a waiting move with Sorting switched off.
import { existsSync, mkdirSync, mkdtempSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { APIRequestContext, Locator, Page } from "@playwright/test";
import { expect, test } from "./fixtures";

test.describe.configure({ mode: "serial" }); // each step builds on the one before

// The made-up folder must not be a system folder (those are only listed, never read), so on a
// Windows runner not under AppData, where the usual temp folder is.
const scratch = process.env.E2E_FILES ?? process.env.RUNNER_TEMP ?? tmpdir();
const folder = mkdtempSync(join(scratch, "solid-e2e-"));
const filed = join(folder, "filed");
const header = { "X-Solid-Request": "1" };

async function post(request: APIRequestContext, url: string, data?: object) {
  const answer = await request.post(url, { headers: header, data });
  expect(answer.ok(), `${url}: ${await answer.text()}`).toBeTruthy();
  return answer.json();
}

const rootId = async (request: APIRequestContext): Promise<string> => {
  const roots = await (await request.get("/api/roots")).json();
  return roots.find((r: { root_path: string }) => r.root_path === folder).id;
};

/** Read new files now, not at the next two-minute round or when the computer is idle. */
async function readNow(request: APIRequestContext) {
  await post(request, `/api/roots/${await rootId(request)}/reconcile`);
  await post(request, "/api/workload/run-now");
}

async function open(page: Page, tab: string) {
  await page.goto("/");
  await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("button", { name: tab }).click();
}

/** Wait for what reading a new file produces. A reading round already under way when the file
 * arrived does not see it, and the next one is up to two minutes later: so ask again each time. */
async function showsOnceRead(request: APIRequestContext, page: Page, tab: string, sign: Locator) {
  await expect(async () => {
    await post(request, "/api/workload/run-now");
    await open(page, tab);
    await expect(sign).toBeVisible({ timeout: 3000 });
  }).toPass({ timeout: 120_000 });
}

/** Printed when the journey fails: how far the app got with a made-up file. */
async function sayWhatBecameOf(request: APIRequestContext, name: string) {
  const files = await (await request.get("/api/assets")).json();
  const row = files.find((f: { filename: string }) => f.filename === name);
  const waiting = await (await request.get("/api/proposals")).json();
  console.log(
    JSON.stringify({
      listed: Boolean(row),
      status: row?.status,
      level: row?.work_level,
      text: row?.text_source,
      seen: row?.last_seen_at,
      note: row?.read_note,
      filed: row?.links.length,
      proposals: waiting.map((p: { action_type: string; status: string }) => `${p.action_type} ${p.status}`),
      now: new Date().toISOString(),
    })
  );
}

const inQuarantine = (): string[] =>
  existsSync(join(folder, ".solid_quarantine"))
    ? (readdirSync(join(folder, ".solid_quarantine"), { recursive: true }) as string[])
    : [];

test.beforeAll(async ({ request }) => {
  // It approves whatever waits in the inbox and adds a rule, so never on an app somebody uses.
  const roots = await (await request.get("/api/roots")).json();
  expect(roots, "only for an empty app: this one already watches folders").toEqual([]);
  writeFileSync(join(folder, "trip report.txt"), "Notes from a made-up site visit about timber.");
  const keys = await (await request.get("/api/settings/api-keys")).json();
  expect(keys.anthropic.configured || keys.deepseek.configured, "AI keys must not be set").toBeFalsy();
});

test.afterAll(async ({ request }) => {
  // Nothing was sent to a cloud AI, nor was a call tried: every call is counted before it is made.
  const usage = await (await request.get("/api/usage/breakdown")).json();
  expect(usage.providers).toEqual([]);
  expect(usage.today_spend_usd).toBe(0);
});

test("add a folder and see a file in it", async ({ page }) => {
  await page.goto("/");
  await page.getByPlaceholder("e.g. Photos").fill("End to end");
  await page.getByRole("textbox", { name: "Folder" }).fill(folder);
  await expect(page.getByLabel("Private: never sent to cloud AI")).toBeChecked();
  await page.getByRole("button", { name: "Add Watched Folder" }).click();
  await expect(page.getByText("Folder added.")).toBeVisible();

  const search = page.getByPlaceholder("Quick search assets...");
  await expect(async () => {
    await search.fill("trip report");
    await search.press("Enter");
    // The box opens Projects & Hub, which runs the search and shows it there.
    await expect(page.getByText("Search Results (1)")).toBeVisible({ timeout: 3000 });
    await expect(page.getByPlaceholder(/Search across/)).toHaveValue("trip report");
  }).toPass({ timeout: 90_000 });
});

test("approve a move that a rule proposes", async ({ page, request }) => {
  mkdirSync(filed);
  const category = await post(request, "/api/categories", { name: "End to end papers" });
  await post(request, "/api/rules", {
    name: "End to end invoices",
    filename_glob: "invoice*",
    target_type: "CATEGORY",
    target_id: category.id,
    auto_move_folder: filed,
  });
  writeFileSync(join(folder, "invoice 7.txt"), "A made-up invoice for three planks.");
  await readNow(request);

  const approve = page.getByRole("button", { name: "Approve", exact: true });
  await showsOnceRead(request, page, "Inbox", approve).catch(async (missed) => {
    await sayWhatBecameOf(request, "invoice 7.txt"); // a file that is missed would be a real fault
    throw missed;
  });
  await expect(page.getByText(join(folder, "invoice 7.txt")).first()).toBeVisible();
  await approve.click();

  await expect.poll(() => existsSync(join(filed, "invoice 7.txt"))).toBeTruthy();
  expect(existsSync(join(folder, "invoice 7.txt"))).toBeFalsy();
});

test("undo the move from the audit trail", async ({ page }) => {
  await page.goto("/");
  page.on("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Audit", exact: true }).click();
  await page.getByRole("button", { name: "Undo", exact: true }).first().click();

  await expect.poll(() => existsSync(join(folder, "invoice 7.txt"))).toBeTruthy();
  expect(existsSync(join(filed, "invoice 7.txt"))).toBeFalsy();
});

test("set a second copy aside and restore it", async ({ page, request }) => {
  const copies = [join(folder, "plan.txt"), join(folder, "plan copy.txt")];
  for (const path of copies) writeFileSync(path, "The same made-up plan, twice.");
  await readNow(request);

  const setAside = page.getByRole("button", { name: "Keep the chosen one, put the others in Quarantine" });
  await showsOnceRead(request, page, "Duplicates", setAside);
  await setAside.click();
  await expect.poll(() => copies.filter((path) => existsSync(path)).length).toBe(1);
  expect(inQuarantine().filter((name) => name.endsWith(".txt"))).toHaveLength(1);
  // The notice offers its own Undo; this journey goes the later way, through the audit trail.
  await page.getByRole("button", { name: "Close", exact: true }).click();

  page.on("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Audit", exact: true }).click();
  await page.getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect.poll(() => copies.filter((path) => existsSync(path)).length).toBe(2);
});

test("with Sorting switched off, a waiting move can still be approved", async ({ page, request }) => {
  const invoice = join(folder, "invoice 8.txt");
  writeFileSync(invoice, "A made-up invoice for eight nails.");
  await readNow(request);
  const card = page.locator(".surface-inset").filter({ hasText: invoice });
  await showsOnceRead(request, page, "Inbox", card);

  const sorting = page.getByRole("switch", { name: "Sorting files" });
  await open(page, "Features");
  await sorting.click();
  await expect(sorting).toHaveText("Off");

  // Sorting's own actions are refused while it is off, and say which feature it is.
  const refused = await request.post("/api/proposals/00000000-0000-0000-0000-000000000000/sort-again", {
    headers: header,
  });
  expect(refused.status()).toBe(409);
  expect((await refused.json()).module).toBe("sorting");

  await open(page, "Inbox");
  await card.getByRole("button", { name: "Approve", exact: true }).click();
  await expect.poll(() => existsSync(join(filed, "invoice 8.txt"))).toBeTruthy();
  expect(existsSync(invoice)).toBeFalsy();

  await open(page, "Features");
  await sorting.click();
  await expect(sorting).toHaveText("On");
});
