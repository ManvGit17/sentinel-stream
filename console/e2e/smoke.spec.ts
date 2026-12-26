import { expect, test } from "@playwright/test";

const username = process.env.E2E_USERNAME ?? "analyst";
const password = process.env.E2E_PASSWORD ?? "";
const key = process.env.E2E_INCIDENT_KEY ?? "";

test("log in, see a live alert, open the incident, approve", async ({ page }) => {
  expect(password, "run this through `make e2e`").not.toBe("");

  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Log in" }).click();

  await expect(page.getByTestId("demo-banner")).toBeVisible();
  await expect(page.getByTestId("alert-row").first()).toBeVisible({ timeout: 30_000 });

  // The scenario's incident: its source address is new on every run.
  const row = page.locator(
    `[data-testid="incident-row"][data-status="awaiting_approval"][data-key="${key}"]`,
  );
  await expect(row).toBeVisible({ timeout: 240_000 });
  await row.getByRole("link", { name: key }).click();

  await expect(page.getByTestId("report")).toContainText("Scripted demo answer");
  await expect(page.getByTestId("attack-chip").first()).toBeVisible();
  const allowed = page.locator('[data-testid="proposal"][data-allowed="true"]');
  await expect(allowed.first()).toBeVisible();

  // The investigator records nothing until every allowed proposal has a decision.
  const count = await allowed.count();
  for (let i = 0; i < count; i += 1) {
    await allowed.nth(i).getByRole("button", { name: "Approve" }).click();
    await expect(allowed.nth(i)).toHaveAttribute("data-status", "approved");
  }
  for (let i = 0; i < count; i += 1) {
    await expect(allowed.nth(i)).toHaveAttribute("data-executed", "true", { timeout: 30_000 });
  }

  const id = page.url().split("/").pop() ?? "";
  const detail = await (await page.request.get(`/api/incidents/${id}`)).json();
  expect(detail.decisions).toHaveLength(count);
  expect(detail.audit).toHaveLength(count);
});
