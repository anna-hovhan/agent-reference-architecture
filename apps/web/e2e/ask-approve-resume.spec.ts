import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, userId: string, role: string) {
  const form = page.getByRole("form", { name: "Dev sign-in" });
  await form.getByLabel("User id").fill(userId);
  await form.getByLabel("Role").selectOption(role);
  await form.getByRole("button", { name: "Use" }).click();
  await expect(page.getByTestId("identity")).toHaveText(`${userId} · ${role}`);
}

test("an agent asks for a refund over the threshold, a lead approves, the agent resumes", async ({ page }) => {
  await page.goto("/");
  await signIn(page, "agent_1", "agent");

  // Ask: the refund is above the threshold, so the run stops and waits for a team lead.
  await page.getByLabel("Question").fill("Refund 120.00 on order ORD-100232, it arrived late.");
  await page.getByRole("button", { name: "Ask" }).click();
  await expect(page.getByTestId("run-banner")).toContainText("Waiting for approval");
  await expect(page.getByTestId("tool-activity")).toContainText("issue_refund");
  const runLink = page.getByTestId("run-link");
  const runId = (await runLink.textContent())?.trim() ?? "";
  expect(runId).toMatch(/^run_/);
  await expect(page.getByTestId("recent-runs").getByRole("link").first()).toContainText("Waiting for approval");
  await expect(page.getByTestId("recent-runs").getByRole("link").first()).toContainText(runId);

  // Resuming before a decision is refused.
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.getByText("Still waiting for a decision on the approval.")).toBeVisible();

  // The agent cannot see the inbox; a lead can, and approves.
  await expect(page.getByRole("link", { name: "Approvals" })).toHaveCount(0);
  await signIn(page, "lead_1", "approver");
  await page.getByRole("link", { name: "Approvals" }).click();
  const card = page.getByTestId("approval-card").filter({ hasText: runId });
  await expect(card).toContainText("issue_refund");
  await expect(card).toContainText('"amount": "120.00"');
  await card.getByLabel("Comment").fill("Late by two weeks; approved.");
  await card.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByTestId("approval-card").filter({ hasText: runId })).toHaveCount(0);

  // Back as the requester: find the run in "Your runs" on the Ask page, resume it, and the refund runs once.
  await signIn(page, "agent_1", "agent");
  await page.getByRole("link", { name: "Ask" }).click();
  await page.getByTestId("recent-runs").getByRole("link").filter({ hasText: runId }).click();
  await expect(page).toHaveURL(new RegExp(`/runs/${runId}$`));
  await expect(page.getByTestId("run-banner")).toContainText("Waiting for approval");
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.getByTestId("run-banner")).toHaveText("Completed.");
  await expect(page.getByTestId("actions")).toContainText("approved");
  await expect(page.getByTestId("actions")).toContainText("ok");
  await expect(page.getByTestId("answer")).toContainText("[");
  await expect(page.getByTestId("usage")).toContainText("tokens");

  // An admin sees the trail.
  await signIn(page, "admin_1", "admin");
  await page.getByRole("link", { name: "Audit" }).click();
  await page.getByLabel("Run id").fill(runId);
  await page.getByRole("button", { name: "Show" }).click();
  const table = page.getByTestId("audit-table");
  await expect(table).toContainText("approval_requested");
  await expect(table).toContainText("approval_decided");
  await expect(table).toContainText("tool_executed");
  await expect(table).toContainText("run_finished");
});

test("a rejected refund is reported and not run", async ({ page }) => {
  await page.goto("/");
  await signIn(page, "agent_2", "agent");
  await page.getByLabel("Question").fill("Refund 99.00 on order ORD-100234, damaged on arrival.");
  await page.getByRole("button", { name: "Ask" }).click();
  await expect(page.getByTestId("run-banner")).toContainText("Waiting for approval");
  const runId = ((await page.getByTestId("run-link").textContent()) ?? "").trim();

  await signIn(page, "lead_2", "approver");
  await page.goto("/approvals");
  const card = page.getByTestId("approval-card").filter({ hasText: runId });
  await card.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByTestId("approval-card").filter({ hasText: runId })).toHaveCount(0);

  await signIn(page, "agent_2", "agent");
  await page.goto(`/runs/${runId}`);
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.getByTestId("run-banner")).toContainText("Rejected by an approver");
  await expect(page.getByTestId("actions")).toContainText("not_executed");
});
