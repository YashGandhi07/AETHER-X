import { expect, test } from "@playwright/test";

import { FIXTURE_EXPERIMENT_ID } from "../src/test/fixtures";
import { fakeBackend } from "./backend";

test("dashboard shows streamed readings and a live chart", async ({ page }) => {
  await fakeBackend(page);
  await page.goto("/");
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
  await fakeBackend(page);
  for (const path of ["/", "/devices", "/benchmarks", `/benchmarks/${FIXTURE_EXPERIMENT_ID}`, "/telemetry", "/settings"]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    // Compare with the device width: mobile emulation widens window.innerWidth to fit overflowing content.
    const deviceWidth = page.viewportSize()!.width;
    const contentWidth = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(contentWidth, path).toBeLessThanOrEqual(deviceWidth);
  }
});
