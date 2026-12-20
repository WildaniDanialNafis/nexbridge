import { expect, test } from "@playwright/test";

test("Dashboard renders the offline and unconfigured state", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /your projects/i })).toBeVisible();
  await expect(page.getByText("OFFLINE", { exact: false }).first()).toBeVisible();
  await expect(page.getByText(/konfigurasi dashboard belum lengkap/i)).toBeVisible();
});

test("primary workspace navigation remains usable on desktop and mobile", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /processes/i }).first().click();
  await expect(page.getByRole("heading", { name: /running processes/i }).first()).toBeVisible();
  await page.getByRole("button", { name: /downloads directory/i }).first().click();
  await expect(page.getByRole("heading", { name: /downloads/i }).first()).toBeVisible();
});

test("dashboard exposes a named refresh control and keyboard-focusable navigation", async ({ page }) => {
  await page.goto("/");
  const refresh = page.getByRole("button", { name: /refresh workspace/i });
  await expect(refresh).toBeVisible();
  await refresh.focus();
  await expect(refresh).toBeFocused();
  await expect(page.getByRole("button", { name: /projects/i }).first()).toBeVisible();
});
