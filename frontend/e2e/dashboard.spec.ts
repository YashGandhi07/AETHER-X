import { expect, test } from "@playwright/test";

import { COMPARE_A, COMPARE_B, FIXTURE_EXPERIMENT_ID } from "../src/test/fixtures";
import { fakeBackend } from "./backend";

test("dashboard shows streamed readings and a live chart", async ({ page }) => {
  await fakeBackend(page);
  await page.goto("/");
  await expect(page).toHaveTitle("Dashboard · NORTHFLINT");
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByRole("region", { name: "CPU usage" })).toContainText("20.0 %");
  await expect(page.getByRole("region", { name: "Logical CPUs" })).toContainText("8");
  await expect(page.getByRole("img", { name: /Live CPU and memory usage, 3 readings/ })).toBeVisible();
});

test("dashboard explains the emergency stop", async ({ page }) => {
  await fakeBackend(page, { stopped: true });
  await page.goto("/");
  await expect(page.getByText("Monitoring stopped")).toBeVisible();
  await expect(page.getByText(/telemetry\/resume/)).toBeVisible();
});

test("dashboard explains an offline backend", async ({ page }) => {
  await fakeBackend(page, { offline: true });
  await page.goto("/");
  await expect(page.getByText("Backend offline")).toBeVisible();
});

test("navigation reaches every section", async ({ page, isMobile }) => {
  await fakeBackend(page);
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: isMobile ? "Primary (mobile)" : "Primary" });
  for (const [link, heading] of [
    [isMobile ? "Devices" : "Devices", "TEST_FIXTURE CPU"],
    ["Benchmarks", "Benchmarks"],
    [isMobile ? "History" : "Telemetry History", "Telemetry History"],
    ["Settings", "Settings"],
  ] as const) {
    await nav.getByRole("link", { name: link, exact: true }).click();
    await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
    await expect(nav.getByRole("link", { name: link, exact: true })).toHaveAttribute("aria-current", "page");
  }
});

test("benchmark list opens an experiment", async ({ page }) => {
  await fakeBackend(page);
  await page.goto("/benchmarks");
  await page.getByRole("link", { name: "Row sums, row-major" }).click();
  await expect(page).toHaveURL(`/benchmarks/${FIXTURE_EXPERIMENT_ID}`);
  await expect(page.getByRole("heading", { name: "Timing statistics" })).toBeVisible();
});

test("comparison page shows a result without sideways scrolling", async ({ page }) => {
  await fakeBackend(page, { comparableExperiments: true });
  await page.goto("/benchmarks");
  await page.getByRole("link", { name: "Compare" }).click();
  await expect(page).toHaveURL("/benchmarks/compare");
  await page.getByLabel("Baseline").selectOption(COMPARE_A);
  await page.getByLabel("Candidate").selectOption(COMPARE_B);
  await expect(page.getByText("Faster in these runs")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Timing per call" })).toBeVisible();
  const contentWidth = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(contentWidth).toBeLessThanOrEqual(page.viewportSize()!.width);
});

test("telemetry history marks saved data and unavailable values", async ({ page }) => {
  await fakeBackend(page);
  await page.goto("/telemetry");
  await expect(page.getByText("Saved · not live")).toBeVisible();
  await expect(page.getByRole("table")).toContainText("Unavailable");
});

test("keyboard users can skip to the content", async ({ page, isMobile }) => {
  test.skip(isMobile, "keyboard navigation is checked on desktop");
  await fakeBackend(page);
  await page.goto("/settings");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();
});

test("no page scrolls sideways", async ({ page }) => {
  await fakeBackend(page, { signedIn: true });
  for (const path of ["/", "/devices", "/actions", "/login", "/benchmarks", `/benchmarks/${FIXTURE_EXPERIMENT_ID}`,
    "/telemetry", "/settings"]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    // Compare with the device width: mobile emulation widens window.innerWidth to fit overflowing content.
    const deviceWidth = page.viewportSize()!.width;
    const contentWidth = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(contentWidth, path).toBeLessThanOrEqual(deviceWidth);
  }
});

test("owner signs in, sees registered devices and creates a pairing code", async ({ page, isMobile }) => {
  await fakeBackend(page);
  await page.goto("/devices");
  await expect(page).toHaveTitle("Devices · NORTHFLINT");
  await expect(page.getByRole("heading", { name: "Sign in to manage devices" })).toBeVisible();
  await page.getByRole("main").getByRole("link", { name: "Sign in" }).click();
  await expect(page).toHaveURL("/login?next=/devices");

  await page.getByLabel("Username").fill("fixture_owner");
  await page.getByLabel("Password").fill("wrong");
  await page.getByRole("button", { name: "Sign in" }).click();
  // Scoped to main: Next.js's route announcer is also role="alert".
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("The username or password is incorrect.");

  await page.getByLabel("Password").fill("TEST_FIXTURE password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL("/devices");
  await expect(page.getByRole("heading", { name: "TEST_FIXTURE desktop" })).toBeVisible();
  const offline = page.getByRole("listitem").filter({ has: page.getByRole("heading", { name: "TEST_FIXTURE offline PC" }) });
  await expect(offline).toContainText("Power state unknown");

  await page.getByLabel("Device name").fill("TEST_FIXTURE new");
  await page.getByRole("button", { name: "Create pairing code" }).click();
  await expect(page.getByText("ABCD-EFGH-JKMN")).toBeVisible();

  if (!isMobile) await expect(page.getByText("Signed in as")).toContainText("fixture_owner");
  await page.getByRole("button", { name: "Sign out" }).first().click();
  await expect(page.getByRole("heading", { name: "Sign in to manage devices" })).toBeVisible();
});

test("login page explains a missing owner account", async ({ page }) => {
  await fakeBackend(page, { ownerInitialized: false });
  await page.goto("/login");
  const main = page.getByRole("main");
  await expect(main.getByText("No owner account yet")).toBeVisible();
  await expect(main.getByText(/manage create-owner/)).toBeVisible();
  await expect(main.getByLabel("Password")).toHaveCount(0);
});

test("actions page is read-only and lists unavailable types", async ({ page }) => {
  await fakeBackend(page, { signedIn: true });
  await page.goto("/actions");
  await expect(page.locator(".badge", { hasText: "Awaiting approval" })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "Shut the device down" })).toContainText("Coming later");
  await expect(page.getByRole("button", { name: /approve|reject|cancel/i })).toHaveCount(0);
});

test("after a reload, changes need the password again", async ({ page }) => {
  await fakeBackend(page);
  await page.goto("/login?next=/devices");
  await page.getByLabel("Username").fill("fixture_owner");
  await page.getByLabel("Password").fill("TEST_FIXTURE password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("button", { name: "Create pairing code" })).toBeVisible();

  await page.reload();
  await expect(page.getByRole("heading", { name: "TEST_FIXTURE desktop" })).toBeVisible();   // reading still works
  await expect(page.getByRole("button", { name: "Create pairing code" })).toHaveCount(0);
  const unlock = page.getByRole("form", { name: "Unlock changes" });
  await unlock.getByLabel(/Password/).fill("wrong");
  await unlock.getByRole("button", { name: "Unlock changes" }).click();
  await expect(unlock.getByRole("alert")).toHaveText("The password is incorrect.");
  await unlock.getByLabel(/Password/).fill("TEST_FIXTURE password");
  await unlock.getByRole("button", { name: "Unlock changes" }).click();
  await expect(page.getByRole("button", { name: "Create pairing code" })).toBeVisible();
  // The token is kept in memory only.
  expect(await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }) + document.cookie)).not.toContain("TEST_FIXTURE-csrf");
});
