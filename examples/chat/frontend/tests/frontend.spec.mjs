import { expect, test } from "@playwright/test";

async function waitForThread(page) {
  await page.getByRole("textbox", { name: "Message input" }).waitFor({ timeout: 30_000 });
}

async function signIn(page, query) {
  await page.goto(`/?${query}`);
  await page.getByLabel("Username").fill("integration");
  await page.getByLabel("Password").fill("integration-test-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Django Agent Runtime" })).toBeVisible();
  if (!query.includes("mode=htmx")) {
    await waitForThread(page);
  }
}

async function send(page, message, htmx = false) {
  await page.getByLabel(htmx ? "Message" : "Message input", { exact: true }).fill(message);
  await page.getByRole("button", { name: htmx ? "Send" : "Send message", exact: true }).click();
}

const runStatus = (page) => page.getByRole("status", { name: "Run status" });
const assistantText = (page) => page.locator('[data-slot="aui_assistant-message-content"] .aui-md').last();
const weatherTemperature = (card) => card.getByText(/^-?\d+(\.\d+)?°C$/);

async function runEvents(page, runId) {
  const response = await page.request.get(`/runtime/runs/${runId}/events/`);
  expect(response.ok()).toBe(true);
  return (await response.json()).events;
}

function calledTool(events, name) {
  return events.some((event) => event.event_type === "tool_called" &&
    event.payload.item?.raw_item?.name === name);
}

async function expectReply(page, match = /\S/) {
  await expect(runStatus(page)).toHaveText("completed");
  await expect(assistantText(page)).toHaveText(match);
}

async function openTool(page) {
  const group = page.locator('[data-slot="tool-group-trigger"]');
  if (await group.getAttribute("aria-expanded") === "false") await group.click();
  const tool = page.locator('[data-slot="tool-fallback-trigger"]');
  if (await tool.getAttribute("aria-expanded") === "false") await tool.click();
}

// 多轮审批会保留前一批工具卡片，按当前批次的工具组操作。
async function latestToolGroup(page) {
  const group = page.locator('[data-slot="tool-group-root"]').last();
  const trigger = group.locator('[data-slot="tool-group-trigger"]');
  if (await trigger.getAttribute("aria-expanded") === "false") await trigger.click();
  return group;
}

async function submitWithRunId(page, message) {
  const started = page.waitForResponse((response) =>
    response.request().method() === "POST" && response.url().endsWith("/runs/ui-stream/"),
  );
  await send(page, message);
  return (await started).headers()["x-agent-run-id"];
}

test("the named Tool UI renders the SDK tool result and restores it after refresh", async ({ page }) => {
  await signIn(page, "scenario=tool-ui&thread=weather-approved");
  await expect(page.getByLabel("Message input", { exact: true })).toHaveValue("weather Shanghai");
  const runId = await submitWithRunId(page, "weather Shanghai");
  const card = page.getByRole("region", { name: "Weather Tool UI" });
  await expect(runStatus(page)).toHaveText("waiting_approval");
  await expect(weatherTemperature(card)).toHaveCount(0);
  const decision = page.waitForResponse((response) =>
    response.request().method() === "POST" && response.url().endsWith(`/${runId}/approvals/`),
  );
  await card.getByRole("button", { name: "Allow", exact: true }).click();
  expect((await decision).ok()).toBe(true);
  await expect(weatherTemperature(card)).toBeVisible();
  await expect(card.getByText(/^Humidity \d+%$/)).toBeVisible();
  const temperature = await weatherTemperature(card).innerText();
  await expect(runStatus(page)).toHaveText("completed");

  // 专用界面使用 SDK tool_output；这个工具不发送独立的 Data UI 事件。
  const events = await runEvents(page, runId);
  expect(calledTool(events, "getWeather")).toBe(true);
  expect(events.some((event) => event.event_type === "tool_output" &&
    JSON.stringify(event.payload).includes("temperatureC"))).toBe(true);
  expect(events.some((event) => event.event_type === "custom_data")).toBe(false);

  const replay = page.waitForResponse((response) => response.url().endsWith(`/${runId}/ui-stream/`));
  await page.reload();
  await waitForThread(page);
  expect((await replay).headers()["x-agent-run-id"]).toBe(runId);
  await expect(card).toHaveCount(1);
  await expect(card.getByText("Shanghai", { exact: true })).toBeVisible();
  await expect(weatherTemperature(card)).toHaveText(temperature);
});

test("denying the named Tool UI does not execute the tool or render its result card", async ({ page }) => {
  await signIn(page, "scenario=tool-ui&thread=weather-denied");
  const runId = await submitWithRunId(page, "weather Shanghai");
  const card = page.getByRole("region", { name: "Weather Tool UI" });
  await expect(runStatus(page)).toHaveText("waiting_approval");
  const decision = page.waitForResponse((response) =>
    response.request().method() === "POST" && response.url().endsWith(`/${runId}/approvals/`),
  );
  await card.getByRole("button", { name: "Deny", exact: true }).click();
  expect((await decision).ok()).toBe(true);
  await expectReply(page);
  await expect(weatherTemperature(card)).toHaveCount(0);
  const events = await runEvents(page, runId);
  expect(events.some((event) => event.event_type === "run_status_changed" &&
    event.payload.approval_decision?.decisions?.[0] === false)).toBe(true);
  expect(events.some((event) => event.event_type === "tool_output" &&
    JSON.stringify(event.payload).includes("temperatureC"),
  )).toBe(false);
});

test("AI SDK streams partial text and assistant-ui reloads the completed turn", async ({ page }) => {
  await signIn(page, "thread=assistant-text");
  await expect(page.locator('script[src*="/bundles/react.js"]')).toHaveAttribute("src", /\?v=\d+$/);
  await expect(page.locator('link[href*="/bundles/thread.css"]')).toHaveAttribute("href", /\?v=\d+$/);
  await expect(page.locator(".aui-thread-root")).toBeVisible();
  await expect(page.locator(".aui-thread-root")).toHaveCSS("display", "flex");
  const composer = page.locator('[data-slot="aui_composer-shell"]');
  await expect(composer).toHaveCSS("border-top-width", "1px");
  await expect(composer).toHaveCSS("padding-inline-start", "8px");
  await page.evaluate(() => {
    window.streamSnapshots = [];
    const observer = new MutationObserver(() => {
      const messages = [...document.querySelectorAll('[data-slot="aui_assistant-message-content"] .aui-md')];
      const text = messages.at(-1)?.textContent;
      if (text && window.streamSnapshots.at(-1) !== text) {
        window.streamSnapshots.push(text);
      }
    });
    observer.observe(document.getElementById("chat"), { childList: true, characterData: true, subtree: true });
  });
  const prompt = "Explain the water cycle in about 250 words with several paragraphs.";
  const responsePromise = page.waitForResponse((response) => response.url().endsWith("/runs/ui-stream/"));
  await send(page, prompt);
  const response = await responsePromise;
  expect(response.headers()["x-vercel-ai-ui-message-stream"]).toBe("v1");
  await expectReply(page);
  const answer = await assistantText(page).innerText();
  const snapshots = await page.evaluate(() => window.streamSnapshots);
  const normalized = (text) => text.replace(/\s+/g, " ").trim();
  const complete = normalized(answer);
  expect(snapshots.some((snapshot) => {
    const prefix = normalized(snapshot);
    return prefix.length >= 15 && prefix.length < complete.length && complete.startsWith(prefix);
  })).toBe(true);
  await page.reload();
  await waitForThread(page);
  await expect(assistantText(page)).toHaveText(answer);
  await expect(page.locator('[data-role="assistant"]')).toHaveCount(1);
  await expect(runStatus(page)).toHaveText("completed");
});

test("assistant-ui reconnects to the same paused run and displays a tool result and component", async ({ page }) => {
  await signIn(page, "thread=assistant-approval");
  const responsePromise = page.waitForResponse((response) => response.url().endsWith("/runs/ui-stream/"));
  await send(page, "upper hello");
  const runId = (await responsePromise).headers()["x-agent-run-id"];
  const allow = page.getByRole("button", { name: "Allow", exact: true });
  await expect(runStatus(page)).toHaveText("waiting_approval");
  await openTool(page);
  await expect(allow).toBeVisible();
  const reconnect = page.waitForResponse((response) => response.url().endsWith(`/${runId}/ui-stream/`));
  await page.reload();
  await waitForThread(page);
  expect((await reconnect).headers()["x-agent-run-id"]).toBe(runId);
  await expect(runStatus(page)).toHaveText("waiting_approval");
  await openTool(page);
  await expect(allow).toBeVisible();
  const approval = page.waitForResponse((response) => response.url().endsWith(`/${runId}/approvals/`));
  await allow.click();
  expect((await approval).ok()).toBe(true);
  await expect(page.getByRole("region", { name: "Uppercase preview" })).toContainText("HELLO");
  await expectReply(page, /HELLO/);
  const reply = await assistantText(page).innerText();
  await openTool(page);
  await expect(page.locator('[data-slot="tool-fallback-result"]')).toContainText("HELLO");
  await page.reload();
  await waitForThread(page);
  await expect(page.getByRole("region", { name: "Uppercase preview" })).toContainText("HELLO");
  await expect(assistantText(page)).toHaveText(reply);
  await expect(allow).toHaveCount(0);
});

test("assistant-ui cancels the server-side execution and refresh preserves status", async ({ page }) => {
  await signIn(page, "thread=assistant-cancel");
  const runId = await submitWithRunId(page, "slow hello");
  await expect(runStatus(page)).toHaveText("running");
  await expect.poll(async () => calledTool(await runEvents(page, runId), "wait_for_cancellation")).toBe(true);
  const cancellation = page.waitForResponse((response) => response.url().endsWith("/cancel/"));
  await page.getByRole("button", { name: "Stop generating" }).click();
  expect((await cancellation).ok()).toBe(true);
  await expect(runStatus(page)).toHaveText("cancelled");
  await page.getByLabel("Message input", { exact: true }).fill("next turn");
  await expect(page.getByRole("button", { name: "Send message", exact: true })).toBeEnabled();
  await page.reload();
  await waitForThread(page);
  await expect(runStatus(page)).toHaveText("cancelled");
  await expect(page.getByRole("button", { name: "Allow", exact: true })).toHaveCount(0);
});

test("HTMX opens Native SSE, approves a reloaded run and renders custom data", async ({ page }) => {
  await signIn(page, "mode=htmx&thread=htmx-approval");
  const connection = page.waitForResponse((response) => /\/runs\/[\w-]+\/stream\/$/.test(response.url()));
  await send(page, "upper htmx", true);
  expect((await connection).headers()["content-type"]).toBe("text/event-stream");
  await expect(page.getByText("Waiting for approval", { exact: true })).toBeVisible();
  await page.reload();
  const turn = page.locator("#current-turn");
  await expect(turn.getByText("uppercase", { exact: true }).first()).toBeVisible();
  await page.getByRole("radio", { name: "Approve" }).check();
  await page.getByRole("button", { name: "Submit decisions" }).click();
  await expect(turn.locator("[data-tool-preview]")).toContainText("Uppercase preview");
  await expect(turn.locator("[data-tool-preview]")).toContainText("HTMX");
  await expect(turn.locator("[data-text-preview]")).toContainText("HTMX");
  await expect(turn.getByText("Completed", { exact: true })).toBeVisible();
  await page.reload();
  await expect(turn.locator("[data-text-preview]")).toContainText("HTMX");
});

test("Thread shows handoff, mixed decisions and a second approval after reload", async ({ page }) => {
  await signIn(page, "scenario=workflow&thread=advanced-workflow");
  await expect(page.getByLabel("Message input", { exact: true })).toHaveValue("workflow hello");
  const runId = await submitWithRunId(page, "workflow hello");
  const approvalUrl = `/runtime/runs/${runId}/approvals/`;
  await expect(runStatus(page)).toHaveText("waiting_approval");
  await expect(page.getByText("Agent: Formatter", { exact: true })).toBeVisible();
  const first = await (await page.request.get(approvalUrl)).json();
  expect(first.items).toHaveLength(2);
  const group = await latestToolGroup(page);
  const tools = group.locator('[data-slot="tool-fallback-root"]');
  await expect(tools).toHaveCount(2);
  const firstTool = tools.filter({ hasText: "hello first" });
  const secondTool = tools.filter({ hasText: "hello second" });
  await firstTool.getByRole("button", { name: "Allow", exact: true }).click();
  expect((await (await page.request.get(approvalUrl)).json()).batch_id).toBe(first.batch_id);
  await secondTool.getByRole("button", { name: "Deny", exact: true }).click();
  await expect.poll(async () => {
    const response = await page.request.get(approvalUrl);
    return response.ok() ? (await response.json()).batch_id : first.batch_id;
  }).not.toBe(first.batch_id);

  const reconnect = page.waitForResponse((response) => response.url().endsWith(`/${runId}/ui-stream/`));
  await page.reload();
  await waitForThread(page);
  expect((await reconnect).headers()["x-agent-run-id"]).toBe(runId);
  await expect(runStatus(page)).toHaveText("waiting_approval");
  const finalGroup = await latestToolGroup(page);
  await finalGroup.getByRole("button", { name: "Allow", exact: true }).click();
  await expectReply(page);
  const cards = page.getByRole("region", { name: "Uppercase preview" });
  await expect(cards).toHaveCount(2);
  await expect(cards.first()).toContainText("HELLO FIRST");
  await expect(cards.last()).toContainText("HELLO FINAL");
  const { runs } = await (await page.request.get("/runtime/sessions/advanced-workflow/runs/")).json();
  expect(runs.map((run) => run.run_id)).toEqual([runId]);
});

test("HTMX approves a Run started by Thread, which restores the same result", async ({ page }) => {
  await signIn(page, "scenario=handover&thread=cross-client");
  const runId = await submitWithRunId(page, "upper transfer");
  await expect(runStatus(page)).toHaveText("waiting_approval");
  await page.getByRole("link", { name: "HTMX", exact: true }).click();
  await page.getByRole("radio", { name: "Approve" }).check();
  const approving = page.waitForResponse((response) =>
    response.request().method() === "POST" && response.url().endsWith(`/${runId}/approvals/`),
  );
  await page.getByRole("button", { name: "Submit decisions" }).click();
  expect((await approving).ok()).toBe(true);
  const restored = page.waitForResponse((response) => response.url().endsWith(`/${runId}/ui-stream/`));
  await page.getByRole("link", { name: "assistant-ui", exact: true }).click();
  await waitForThread(page);
  expect((await restored).headers()["x-agent-run-id"]).toBe(runId);
  await expect(runStatus(page)).toHaveText("completed");
  await expect(page.getByRole("region", { name: "Uppercase preview" })).toHaveCount(1);
  await expect(assistantText(page)).toHaveText(/TRANSFER/);
});

test("Thread resumes a detached stream with one complete answer on the same Run", async ({ page }) => {
  await signIn(page, "scenario=reconnect&thread=detached");
  // 在浏览器收到第一段文本时点击，避免测试进程调度延迟让 Run 提前结束。
  await page.evaluate(() => {
    const chat = document.getElementById("chat");
    const observer = new MutationObserver(() => {
      const text = chat.querySelector('[data-slot="aui_assistant-message-content"] .aui-md');
      const control = chat.querySelector("[data-disconnect-stream]");
      if (control && text?.textContent.length > 15) {
        window.reconnectPrefix = text.textContent;
        observer.disconnect();
        control.click();
      }
    });
    observer.observe(chat, { childList: true, subtree: true, characterData: true });
  });
  const runId = await submitWithRunId(page, "stream");
  await expect(page.getByRole("button", { name: "Resume generating", exact: true })).toBeVisible();
  const detail = await (await page.request.get(`/runtime/runs/${runId}/`)).json();
  expect(["running", "completed"]).toContain(detail.status);
  const resumed = page.waitForResponse((response) => response.url().endsWith(`/${runId}/ui-stream/`));
  await page.getByRole("button", { name: "Resume generating", exact: true }).click();
  expect((await resumed).headers()["x-agent-run-id"]).toBe(runId);
  await expectReply(page);
  const prefix = (await page.evaluate(() => window.reconnectPrefix)).trim();
  const text = (await assistantText(page).textContent()).trim();
  expect(text.startsWith(prefix)).toBe(true);
  expect(text.length).toBeGreaterThan(prefix.length);
  expect(text.indexOf(prefix, prefix.length)).toBe(-1);
  await expect(page.locator('[data-role="assistant"]')).toHaveCount(1);
});

test("Thread renders the model's component tree and restores it after refresh", async ({ page }) => {
  await signIn(page, "scenario=generative-ui&thread=generative-ui");
  const prompt = await page.getByRole("textbox", { name: "Message input" }).inputValue();
  const runId = await submitWithRunId(page, prompt);
  const generated = page.getByRole("region", { name: "Generated interface" });
  const table = generated.getByRole("table");
  const deadline = Number(process.env.AGENT_RUNTIME_EXAMPLE_TIMEOUT || "60") * 1_000;
  await expect(runStatus(page)).toHaveText("completed", { timeout: deadline + 15_000 });
  await expect(generated).toContainText("Shipping comparison");
  await expect(generated.locator('[data-aui="card"]')).toHaveCSS("padding-top", "16px");
  await expect(table).toContainText("Express");
  await expect(table).toContainText("Economy");
  await expect(table).toContainText("80");
  await expect(table).toContainText("45");
  await expect(generated.locator('[data-aui="fact"]').first()).toBeVisible();
  const assistant = page.locator('[data-role="assistant"]').last();
  await expect(assistant).not.toContainText(/"_type"\s*:\s*"Card"/);
  const { usage } = await (await page.request.get(`/runtime/runs/${runId}/`)).json();
  expect(usage.total_tokens).toBeGreaterThan(0);
  const footer = assistant.locator('[data-slot="aui_assistant-message-footer"]');
  const tokenUsage = footer.locator('[data-slot="run-token-usage"]');
  const format = new Intl.NumberFormat("en-US");
  const total = format.format(usage.total_tokens);
  await expect(tokenUsage).toBeVisible();
  await expect(tokenUsage).toContainText(`${total} tokens`);
  await expect(tokenUsage).toHaveAttribute(
    "title", `Input: ${format.format(usage.input_tokens)} tokens · Output: ${format.format(usage.output_tokens)} tokens`,
  );
  const cells = table.locator("th, td");
  const original = await cells.allTextContents();
  const events = await runEvents(page, runId);
  expect(calledTool(events, "present")).toBe(true);
  expect(events.some((event) => event.event_type === "tool_output" &&
    JSON.stringify(event.payload).includes("Shipping comparison"))).toBe(true);

  const replay = page.waitForResponse((response) => response.url().endsWith(`/${runId}/ui-stream/`));
  await page.reload();
  await waitForThread(page);
  expect((await replay).headers()["x-agent-run-id"]).toBe(runId);
  await expect(generated).toHaveCount(1);
  await expect(cells).toHaveText(original);
  await expect(tokenUsage).toContainText(`${total} tokens`);
  await expect(assistant).not.toContainText(/"_type"\s*:\s*"Card"/);
});

test("Thread renders a validated structured result and native inspector shows usage and timeline", async ({ page }) => {
  await signIn(page, "scenario=report&thread=structured-report");
  const runId = await submitWithRunId(page, "Hello from Django");
  await expect(runStatus(page)).toHaveText("completed");
  await expect(page.getByRole("region", { name: "Text report" })).toContainText("Hello from Django");
  const detail = await (await page.request.get(`/runtime/runs/${runId}/`)).json();
  expect(detail.final_output).toEqual({ text: "Hello from Django", words: 3, characters: 17 });
  expect(detail.usage.total_tokens).toBeGreaterThan(0);
  await page.getByRole("link", { name: "Inspect runs" }).click();
  await expect(page.getByRole("heading", { name: "Run inspector" })).toBeVisible();
  await expect(page.locator("#inspect-usage")).toContainText("tokens");
  await expect(page.getByRole("list", { name: "Run events" })).toContainText("completed");
  await expect(page.getByRole("status", { name: "Inspector connection" })).toHaveText("Run ended");
});

test("a waiting session holds its own queue while another session runs", async ({ page }) => {
  await signIn(page, "scenario=sessions&thread=queue-a");
  const runId = await submitWithRunId(page, "upper blocking");
  await expect(runStatus(page)).toHaveText("waiting_approval");
  await page.getByRole("link", { name: "HTMX", exact: true }).click();
  await send(page, "queued turn", true);
  await expect.poll(async () => {
    const { runs } = await (await page.request.get("/runtime/sessions/queue-a/runs/")).json();
    return runs.map((run) => run.status);
  }).toEqual(["waiting_approval", "pending"]);
  await page.goto("/?mode=htmx&thread=queue-b");
  await send(page, "independent turn", true);
  await expect(page.getByText("Completed", { exact: true })).toBeVisible();
  await page.goto("/?scenario=sessions&thread=queue-a");
  await waitForThread(page);
  const group = await latestToolGroup(page);
  await group.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(runStatus(page)).toHaveText("completed");
  await expect.poll(async () => {
    const { runs } = await (await page.request.get("/runtime/sessions/queue-a/runs/")).json();
    expect(runs[0].run_id).toBe(runId);
    return runs.map((run) => run.status);
  }).toEqual(["completed", "completed"]);
});

test("Session recall survives refresh and stays isolated from another session", async ({ page }) => {
  await signIn(page, "scenario=memory&thread=remember-a");
  await send(page, "remember blue");
  await expect(runStatus(page)).toHaveText("completed");
  await page.reload();
  await waitForThread(page);
  await send(page, "recall");
  await expectReply(page, /blue/i);
  await page.goto("/?thread=remember-b");
  await waitForThread(page);
  await send(page, "recall");
  await expectReply(page, /nothing|no .*remember|don.t remember/i);
  await expect(assistantText(page)).not.toContainText(/blue/i);
});

test("a real runtime deadline ends the Run and the same session can continue", async ({ page }) => {
  const deadline = Number(process.env.AGENT_RUNTIME_EXAMPLE_TIMEOUT || "60") * 1_000;
  test.setTimeout(deadline + 120_000);
  await signIn(page, "scenario=timeout&thread=deadline");
  const runId = await submitWithRunId(page, "timeout");
  await expect(runStatus(page)).toHaveText("failed", { timeout: deadline + 20_000 });
  const detail = await (await page.request.get(`/runtime/runs/${runId}/`)).json();
  expect(detail.error).toContain("timed out");
  expect(calledTool(await runEvents(page, runId), "wait_for_cancellation")).toBe(true);
  await send(page, "after timeout");
  await expectReply(page);
});

test("host admission rejects a restricted Agent before creating any Run", async ({ page }) => {
  await signIn(page, "scenario=access&thread=restricted");
  const denied = page.waitForResponse((response) => response.url().endsWith("/runs/ui-stream/"));
  await send(page, "Request a restricted report");
  expect((await denied).status()).toBe(403);
  await expect(page.getByRole("alert").last()).toContainText("Access to this agent is denied");
  expect((await page.request.get("/runtime/sessions/restricted/runs/")).status()).toBe(404);
});

test("a different authenticated owner cannot read, cancel or approve the demo Run", async ({ page, playwright, baseURL }) => {
  await signIn(page, "thread=owner-only");
  const runId = await submitWithRunId(page, "upper private");
  await expect(runStatus(page)).toHaveText("waiting_approval");
  const other = await playwright.request.newContext({ baseURL });
  try {
    await other.get("/login/");
    const csrf = (await other.storageState()).cookies.find((cookie) => cookie.name === "csrftoken");
    const login = await other.post("/login/", {
      form: { username: "other-integration", password: "other-test-password", csrfmiddlewaretoken: csrf.value },
    });
    expect(new URL(login.url()).pathname).toBe("/");
    const token = (await other.storageState()).cookies.find((cookie) => cookie.name === "csrftoken");
    for (const path of [
      `/runtime/runs/${runId}/`, `/runtime/runs/${runId}/stream/`,
      `/runtime/runs/${runId}/ui-stream/`, `/runtime/runs/${runId}/approvals/`,
      "/runtime/sessions/owner-only/runs/", `/inspect/owner-only/?run=${runId}`,
    ]) {
      expect((await other.get(path)).status(), path).toBe(404);
    }
    const options = { headers: { "X-CSRFToken": token.value } };
    expect((await other.post(`/runtime/runs/${runId}/cancel/`, options)).status()).toBe(404);
    const batch = await (await page.request.get(`/runtime/runs/${runId}/approvals/`)).json();
    expect((await other.post(`/runtime/runs/${runId}/approvals/`, {
      ...options, data: { batch_id: batch.batch_id, decisions: [true] },
    })).status()).toBe(404);
    await expect(runStatus(page)).toHaveText("waiting_approval");
  } finally {
    await other.dispose();
  }
});
