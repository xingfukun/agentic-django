import { expect, test } from "@playwright/test";

async function signIn(page, query) {
  await page.goto(`/?${query}`);
  await page.getByLabel("Username").fill("integration");
  await page.getByLabel("Password").fill("integration-test-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Django Agent Runtime" })).toBeVisible();
}

async function send(page, message) {
  await page.getByLabel("Message", { exact: true }).fill(message);
  await page.getByRole("button", { name: "Send", exact: true }).click();
}

test("AI SDK streams partial text and assistant-ui reloads the completed turn", async ({ page }) => {
  await signIn(page, "thread=assistant-text");
  await page.evaluate(() => {
    window.streamSnapshots = [];
    const observer = new MutationObserver(() => {
      const messages = [...document.querySelectorAll('[data-testid="message-text"]')];
      const text = messages.at(-1)?.textContent;
      if (text && window.streamSnapshots.at(-1) !== text) {
        window.streamSnapshots.push(text);
      }
    });
    observer.observe(document.getElementById("chat"), { childList: true, characterData: true, subtree: true });
  });
  const prompt = Array.from({ length: 24 }, (_, index) => `word-${index + 1}`).join(" ");
  const answer = `You said: ${prompt}`;
  const responsePromise = page.waitForResponse((response) => response.url().endsWith("/runs/ui-stream/"));
  await send(page, prompt);
  const response = await responsePromise;
  expect(response.headers()["x-vercel-ai-ui-message-stream"]).toBe("v1");
  const text = page.getByText(answer, { exact: true });
  await expect(text).toBeVisible();
  const snapshots = await page.evaluate(() => window.streamSnapshots);
  expect(snapshots.some((snapshot) => snapshot.startsWith("You said:") &&
    snapshot !== answer && answer.startsWith(snapshot)), JSON.stringify(snapshots)).toBe(true);
  await expect(page.getByRole("status")).toHaveText("completed");
  await page.reload();
  await expect(text).toHaveCount(1);
  await expect(page.getByRole("status")).toHaveText("completed");
});

test("assistant-ui reconnects to the same paused run and displays a tool result and component", async ({ page }) => {
  await signIn(page, "thread=assistant-approval");
  const responsePromise = page.waitForResponse((response) => response.url().endsWith("/runs/ui-stream/"));
  await send(page, "upper hello");
  const runId = (await responsePromise).headers()["x-agent-run-id"];
  const submit = page.getByRole("button", { name: "Submit decisions" });
  await expect(page.getByRole("status")).toHaveText("waiting_approval");
  await expect(submit).toBeVisible();
  const reconnect = page.waitForResponse((response) => response.url().endsWith(`/${runId}/ui-stream/`));
  await page.reload();
  expect((await reconnect).headers()["x-agent-run-id"]).toBe(runId);
  await expect(submit).toBeVisible();
  await page.getByRole("radio", { name: "Approve" }).check();
  await submit.click();
  await expect(page.getByTestId("tool-result")).toContainText("uppercase: HELLO");
  await expect(page.getByRole("region", { name: "Uppercase preview" })).toContainText("HELLO");
  await expect(page.getByText("Tool result: HELLO", { exact: true })).toHaveCount(1);
  await expect(page.getByRole("status")).toHaveText("completed");
  await page.reload();
  await expect(page.getByRole("region", { name: "Uppercase preview" })).toContainText("HELLO");
  await expect(page.getByText("Tool result: HELLO", { exact: true })).toHaveCount(1);
  await expect(submit).toHaveCount(0);
});

test("assistant-ui cancels the server-side execution and refresh preserves status", async ({ page }) => {
  await signIn(page, "thread=assistant-cancel");
  await send(page, "slow hello");
  await expect(page.getByRole("status")).toHaveText("running");
  await page.getByRole("button", { name: "Cancel run" }).click();
  await expect(page.getByRole("status")).toHaveText("cancelled");
  await page.getByLabel("Message", { exact: true }).fill("next turn");
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeEnabled();
  await page.reload();
  await expect(page.getByRole("status")).toHaveText("cancelled");
});

test("HTMX opens Native SSE, approves a reloaded run and renders custom data", async ({ page }) => {
  await signIn(page, "mode=htmx&thread=htmx-approval");
  const connection = page.waitForResponse((response) => /\/runs\/[\w-]+\/stream\/$/.test(response.url()));
  await send(page, "upper htmx");
  expect((await connection).headers()["content-type"]).toBe("text/event-stream");
  await expect(page.getByText("Waiting for approval", { exact: true })).toBeVisible();
  await page.reload();
  const turn = page.locator("#current-turn");
  await expect(turn.getByText("uppercase", { exact: true }).first()).toBeVisible();
  await page.getByRole("radio", { name: "Approve" }).check();
  await page.getByRole("button", { name: "Submit decisions" }).click();
  await expect(turn.locator("[data-tool-preview]")).toContainText("Uppercase preview");
  await expect(turn.locator("[data-tool-preview]")).toContainText("HTMX");
  await expect(turn.getByText("Tool result: HTMX", { exact: true })).toBeVisible();
  await expect(turn.getByText("Completed", { exact: true })).toBeVisible();
  await page.reload();
  await expect(turn.getByText("Tool result: HTMX", { exact: true })).toBeVisible();
});
