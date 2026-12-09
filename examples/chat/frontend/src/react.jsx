import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { useChat } from "@ai-sdk/react";
import { DefaultChatTransport, readUIMessageStream } from "ai";
import { useAISDKRuntime } from "@assistant-ui/ai-sdk";
import { defaultGenerativeUILibrary, renderGenerativeUI } from "@assistant-ui/generative-ui/react";
import {
  AssistantRuntimeProvider, AuiConfig, Tools, defineToolkit, useAssistantDataUI, useAuiState,
} from "@assistant-ui/react";
import { Thread } from "@/components/assistant-ui/elements/thread.aui";
import { ToolFallback } from "@/components/assistant-ui/elements/tool-fallback.aui";
import { WeatherCard } from "@/components/assistant-ui/elements/weather-card";
import { Button } from "@/components/ui/button";

const root = document.getElementById("chat");
const { thread, csrf, agent, prompt, scenario } = root.dataset;
const uppercaseToolUI = new URLSearchParams(window.location.search).get("tool-ui") === "uppercase";
const terminal = new Set(["cancelled", "completed", "failed"]);
const endpoint = (runId, action) => `/runtime/runs/${encodeURIComponent(runId)}/${action}/`;

async function loadThread() {
  const response = await fetch(`/runtime/sessions/${encodeURIComponent(thread)}/runs/`);
  if (response.status === 404) return { messages: [], active: null };
  if (!response.ok) throw new Error("Could not load conversation history");
  const { runs } = await response.json();
  const messages = [];
  const active = runs.find((run) => !terminal.has(run.status));
  for (const run of runs) {
    // Thread 只附着到一个 Run；后续排队项可在 Run inspector 查看。
    if (!terminal.has(run.status) && run !== active) continue;
    if (typeof run.input === "string") {
      messages.push({ id: `${run.run_id}-input`, role: "user", parts: [{ type: "text", text: run.input }] });
    }
    if (run === active) continue;
    const url = endpoint(run.run_id, "ui-stream");
    const transport = new DefaultChatTransport({ prepareReconnectToStreamRequest: () => ({ api: url }) });
    const stream = await transport.reconnectToStream({ chatId: thread });
    if (!stream) continue;
    let message;
    for await (const snapshot of readUIMessageStream({ stream, terminateOnError: true })) {
      message = snapshot;
    }
    if (message) messages.push(message);
  }
  return { messages, active: active?.run_id ?? null };
}

function Card({ data }) {
  if (typeof data?.title !== "string" || typeof data?.value !== "string") return null;
  return (
    <section className="my-2 rounded-lg border bg-muted/50 px-4 py-3 text-sm" aria-label={data.title}>
      <strong>{data.title}</strong>
      <p>{data.value}</p>
    </section>
  );
}

function AgentUpdate({ data }) {
  if (typeof data?.agent?.name !== "string") return null;
  return <p className="my-1 text-sm text-muted-foreground">Agent: {data.agent.name}</p>;
}

function Report({ data }) {
  if (typeof data?.text !== "string" || !Number.isInteger(data.words) || !Number.isInteger(data.characters)) return null;
  return (
    <section className="my-2 rounded-lg border bg-muted/50 px-4 py-3 text-sm" aria-label="Text report">
      <p className="font-medium">{data.text}</p>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4">
        <dt>Words</dt><dd>{data.words}</dd>
        <dt>Characters</dt><dd>{data.characters}</dd>
      </dl>
    </section>
  );
}

function DjangoTool(props) {
  const run = useAuiState((state) =>
    state.message.parts.find((part) => part.type === "data" && part.name === "agent-run")?.data,
  );
  const { approval, status, respondToApproval } = props;
  const pending = approval && approval.approved === undefined && !approval.resolution;
  const batch = run?.approval_batch;
  // Django keeps its event stream open while a Run waits for approval.
  const waiting = pending && batch?.items.some(({ index }) => approval.id === `${batch.batch_id}:${index}`);
  const cancelled = run?.status === "cancelled" && props.result === undefined;
  return (
    <ToolFallback
      {...props}
      addResult={undefined}
      resume={undefined}
      respondToApproval={waiting ? respondToApproval : undefined}
      approval={cancelled && pending ? { ...approval, resolution: "cancelled" } : approval}
      status={waiting ? { type: "requires-action", reason: "interrupt" }
        : cancelled ? { type: "incomplete", reason: "cancelled" }
        : status}
    />
  );
}

const tokenFormat = new Intl.NumberFormat("en-US");

function RunTokenUsage() {
  const usage = useAuiState((state) =>
    state.message.parts.find((part) => part.type === "data" && part.name === "agent-usage")?.data,
  );
  if (!Number.isInteger(usage?.total_tokens)) return null;

  const total = tokenFormat.format(usage.total_tokens);
  const input = tokenFormat.format(usage.input_tokens);
  const output = tokenFormat.format(usage.output_tokens);
  return (
    <span
      data-slot="run-token-usage"
      className="ms-2 shrink-0 whitespace-nowrap text-xs tabular-nums text-muted-foreground"
      title={`Input: ${input} tokens · Output: ${output} tokens`}
    >
      {total} tokens<span className="hidden sm:inline">{` · ${input} in · ${output} out`}</span>
    </span>
  );
}

const threadComponents = { ToolFallback: DjangoTool, AssistantFooterExtra: RunTokenUsage };

function parseToolResult(result) {
  if (typeof result !== "string") return result;
  // Agents SDK 以文本传递本示例的 JSON 工具输出。
  try {
    return JSON.parse(result);
  } catch {
    return undefined;
  }
}

function WeatherTool(props) {
  const { approval } = props;
  const pending = approval && approval.approved === undefined && !approval.resolution;
  const result = parseToolResult(props.result);
  const unavailable = props.result !== undefined && typeof result?.temperatureC !== "number";
  return (
    <section aria-label="Weather Tool UI">
      {pending || approval?.approved === false || props.isError || unavailable || props.status.type === "incomplete"
        ? <DjangoTool {...props} />
        : <WeatherCard {...props} result={result} />}
    </section>
  );
}

function UppercaseTool(props) {
  const completed = props.status.type === "complete" && !props.isError
    && props.approval?.approved !== false && typeof props.result === "string";
  return (
    <section aria-label="Uppercase Tool UI">
      {completed
        ? <ToolFallback.Result className="my-2 rounded-lg border p-3" result={props.result} />
        : <DjangoTool {...props} />}
    </section>
  );
}

const displayComponents = {
  Card: defaultGenerativeUILibrary.Card,
  Fact: defaultGenerativeUILibrary.Fact,
  Table: defaultGenerativeUILibrary.Table,
  Text: defaultGenerativeUILibrary.Text,
};

function PresentTool(props) {
  if (props.status.type !== "complete" || props.isError) return <DjangoTool {...props} />;
  const result = parseToolResult(props.result);
  if (result?._type !== "Card") return <DjangoTool {...props} />;
  return (
    <section data-aui="root" className="my-2" aria-label="Generated interface">
      {renderGenerativeUI(result, displayComponents)}
    </section>
  );
}

// Toolkit 只按调用名称渲染，审批与工具执行继续由 Django 管理。
const toolkit = defineToolkit({
  getWeather: { type: "backend", display: "standalone", render: WeatherTool },
  present: { type: "backend", display: "standalone", render: PresentTool },
  ...(uppercaseToolUI && {
    uppercase: { type: "backend", display: "standalone", render: UppercaseTool },
  }),
});
const config = AuiConfig({ tools: Tools({ toolkit }) });

function ChatThread() {
  useAssistantDataUI(uppercaseToolUI ? null : { name: "card", render: Card });
  useAssistantDataUI({ name: "agent-update", render: AgentUpdate });
  useAssistantDataUI({ name: "final-output", render: Report });
  return <Thread components={threadComponents} />;
}

function Chat({ initial }) {
  const activeRun = useRef(initial.active);
  const prefilled = useRef(false);
  const pendingStart = useRef(null);
  const approvalDecisions = useRef(new Map());
  const [actionError, setActionError] = useState("");
  const [disconnected, setDisconnected] = useState(false);
  const transport = useMemo(() => new DefaultChatTransport({
    api: "/runtime/runs/ui-stream/",
    headers: { "X-CSRFToken": csrf },
    prepareSendMessagesRequest({ messages }) {
      const input = messages.at(-1)?.parts.filter((part) => part.type === "text")
        .map((part) => part.text).join("\n") || "";
      return { body: { session_key: thread, input, ...(agent && { agent_key: agent }) } };
    },
    prepareReconnectToStreamRequest() {
      return { api: endpoint(activeRun.current, "ui-stream") };
    },
    async fetch(input, init) {
      const request = fetch(input, init).then((response) => {
        const runId = response.headers.get("X-Agent-Run-ID");
        if (runId) activeRun.current = runId;
        return response;
      });
      if (init?.method === "POST") {
        activeRun.current = null;
        pendingStart.current = request;
        approvalDecisions.current.clear();
        setActionError("");
        setDisconnected(false);
      }
      return request;
    },
  }), []);
  const chat = useChat({ id: thread, messages: initial.messages, transport, resume: Boolean(initial.active) });
  const last = chat.messages.at(-1);
  const state = last?.role === "assistant"
    ? last.parts.find((part) => part.type === "data-agent-run")?.data
    : null;
  const active = state ? !terminal.has(state.status) : Boolean(activeRun.current && chat.status === "streaming");
  const canReconnect = Boolean(
    activeRun.current && chat.status !== "streaming" && chat.status !== "submitted"
    && (active || disconnected || chat.status === "error"),
  );

  async function action(runId, kind, body) {
    const response = await fetch(endpoint(runId, kind), {
      method: "POST", headers: { "X-CSRFToken": csrf, "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error(`Request returned ${response.status}`);
  }

  async function respondToApproval({ approvalId, approved }) {
    const batch = state?.approval_batch;
    const ids = batch?.items.map(({ index }) => `${batch.batch_id}:${index}`);
    if (!ids?.includes(approvalId)) throw new Error("This approval is no longer pending.");
    const decisions = approvalDecisions.current;
    decisions.set(approvalId, approved);
    if (!ids.every((id) => decisions.has(id))) return;

    try {
      await action(state.runId, "approvals", {
        batch_id: batch.batch_id,
        decisions: ids.map((id) => decisions.get(id)),
      });
      ids.forEach((id) => decisions.delete(id));
    } catch (error) {
      decisions.delete(approvalId);
      throw error;
    }
  }

  async function cancelRun() {
    setActionError("");
    try {
      // The server may still be returning the new Run ID when Stop is clicked.
      await pendingStart.current;
      if (activeRun.current) await action(activeRun.current, "cancel", {});
      else await chat.stop();
    } catch (error) {
      setActionError(error.message);
    }
  }

  const runtime = useAISDKRuntime({ ...chat, stop: cancelRun }, {
    joinStrategy: "none",
    onRespondToToolApproval: respondToApproval,
    canResume: canReconnect,
    onResume: reconnect,
  });

  useEffect(() => {
    if (!initial.messages.length && prompt && !prefilled.current) {
      prefilled.current = true;
      runtime.thread.composer.setText(prompt);
    }
  }, [initial.messages.length, runtime]);

  async function disconnect() {
    // 暂停传输以演示重连，不调用运行时的服务端取消 API。
    await chat.stop();
    setDisconnected(true);
  }

  async function reconnect() {
    setActionError("");
    setDisconnected(false);
    try {
      await chat.resumeStream();
    } catch (failure) {
      setActionError(failure.message);
    }
  }

  return (
    <AssistantRuntimeProvider runtime={runtime} config={config}>
      <div className="min-h-0 flex-1">
        <ChatThread />
      </div>
      <div className="mx-auto flex w-full max-w-[44rem] items-center gap-3 px-4 pb-3 text-xs text-muted-foreground empty:hidden">
        {state && <output aria-label="Run status">{state.status}</output>}
        {scenario === "reconnect" && state?.status === "running" && chat.status === "streaming" && (
          <Button size="sm" variant="outline" data-disconnect-stream onClick={disconnect}>Disconnect stream</Button>
        )}
        {canReconnect && (
          <Button size="sm" variant="outline" onClick={reconnect}>Reconnect</Button>
        )}
        {(actionError || chat.error) && <p role="alert" className="text-destructive">{actionError || chat.error.message}</p>}
      </div>
    </AssistantRuntimeProvider>
  );
}

const app = createRoot(root);
loadThread().then((initial) => app.render(<Chat initial={initial} />)).catch((error) => {
  app.render(<p role="alert">{error.message}</p>);
});
