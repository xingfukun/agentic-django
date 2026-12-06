import React, { useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { useChat } from "@ai-sdk/react";
import { DefaultChatTransport, readUIMessageStream } from "ai";
import { useAISDKRuntime } from "@assistant-ui/ai-sdk";
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
} from "@assistant-ui/react";

const root = document.getElementById("chat");
const { thread, csrf } = root.dataset;
const terminal = new Set(["cancelled", "completed", "failed"]);
const endpoint = (runId, action) => `/runtime/runs/${encodeURIComponent(runId)}/${action}/`;

async function loadThread() {
  const response = await fetch(`/runtime/sessions/${encodeURIComponent(thread)}/runs/`);
  if (response.status === 404) return { messages: [], active: null };
  if (!response.ok) throw new Error("Could not load conversation history");
  const { runs } = await response.json();
  const messages = [];
  let active = null;
  for (const run of runs) {
    if (typeof run.input === "string") {
      messages.push({ id: `${run.run_id}-input`, role: "user", parts: [{ type: "text", text: run.input }] });
    }
    if (!terminal.has(run.status)) {
      active ??= run.run_id;
      continue;
    }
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
  return { messages, active };
}

function Text({ text }) {
  return <p data-testid="message-text">{text}</p>;
}

function Tool({ toolName, result }) {
  return <p data-testid="tool-result">{toolName}{result === undefined ? "" : `: ${String(result)}`}</p>;
}

function Card({ data }) {
  if (typeof data?.title !== "string" || typeof data?.value !== "string") return null;
  return <section className="card" aria-label={data.title}><strong>{data.title}</strong><p>{data.value}</p></section>;
}

const parts = { Text, tools: { Fallback: Tool }, data: { by_name: { card: Card } } };

function Message() {
  return <MessagePrimitive.Root className="panel"><MessagePrimitive.Parts components={parts} /></MessagePrimitive.Root>;
}

function ApprovalForm({ batch, submit, busy }) {
  return (
    <form className="panel" onSubmit={(event) => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      void submit(batch.batch_id, batch.items.map((item) => form.get(`decision-${item.index}`) === "yes"));
    }}>
      {batch.items.map((item) => (
        <fieldset key={item.index}>
          <legend>{item.tool_name || "Tool approval"}</legend>
          <pre>{item.arguments}</pre>
          <label><input type="radio" name={`decision-${item.index}`} value="yes" required /> Approve</label>
          <label><input type="radio" name={`decision-${item.index}`} value="no" required /> Reject</label>
        </fieldset>
      ))}
      <button disabled={busy} type="submit">Submit decisions</button>
    </form>
  );
}

function Chat({ initial }) {
  const activeRun = useRef(initial.active);
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const transport = useMemo(() => new DefaultChatTransport({
    api: "/runtime/runs/ui-stream/",
    headers: { "X-CSRFToken": csrf },
    prepareSendMessagesRequest({ messages }) {
      const input = messages.at(-1)?.parts.filter((part) => part.type === "text")
        .map((part) => part.text).join("\n") || "";
      return { body: { session_key: thread, input } };
    },
    prepareReconnectToStreamRequest() {
      return { api: endpoint(activeRun.current, "ui-stream") };
    },
    async fetch(input, init) {
      const response = await fetch(input, init);
      const runId = response.headers.get("X-Agent-Run-ID");
      if (runId) activeRun.current = runId;
      return response;
    },
  }), []);
  const chat = useChat({ id: thread, messages: initial.messages, transport, resume: Boolean(initial.active) });
  const runtime = useAISDKRuntime(chat, { joinStrategy: "none" });
  const last = chat.messages.at(-1);
  const state = last?.role === "assistant"
    ? last.parts.find((part) => part.type === "data-agent-run")?.data
    : null;
  const active = state ? !terminal.has(state.status) : Boolean(activeRun.current && chat.status === "streaming");

  async function action(kind, body) {
    if (!activeRun.current) return;
    setBusy(true);
    setActionError("");
    try {
      const response = await fetch(endpoint(activeRun.current, kind), {
        method: "POST", headers: { "X-CSRFToken": csrf, "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!response.ok) throw new Error(`Request returned ${response.status}`);
    } catch (failure) {
      setActionError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  async function reconnect() {
    setActionError("");
    try {
      await chat.resumeStream();
    } catch (failure) {
      setActionError(failure.message);
    }
  }

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadPrimitive.Root>
        <ThreadPrimitive.Viewport className="transcript" aria-label="Conversation">
          <ThreadPrimitive.Messages components={{ UserMessage: Message, AssistantMessage: Message }} />
        </ThreadPrimitive.Viewport>
        {state?.approval_batch && <ApprovalForm key={state.approval_batch.batch_id} busy={busy}
          batch={state.approval_batch} submit={(batch_id, decisions) => action("approvals", { batch_id, decisions })} />}
        <ComposerPrimitive.Root className="composer">
          <label htmlFor="react-message">Message</label>
          <ComposerPrimitive.Input id="react-message" rows={2} />
          <div className="actions">
            <ComposerPrimitive.Send disabled={active || chat.status === "submitted"}>Send</ComposerPrimitive.Send>
            {active && <button type="button" disabled={busy} onClick={() => action("cancel", {})}>Cancel run</button>}
            {(active || chat.status === "error") && activeRun.current && chat.status !== "streaming" && (
              <button type="button" onClick={reconnect}>Reconnect</button>
            )}
            {state && <span role="status">{state.status}</span>}
          </div>
        </ComposerPrimitive.Root>
        {(actionError || chat.error) && <p role="alert">{actionError || chat.error.message}</p>}
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}

const app = createRoot(root);
loadThread().then((initial) => app.render(<Chat initial={initial} />)).catch((error) => {
  app.render(<p role="alert">{error.message}</p>);
});
