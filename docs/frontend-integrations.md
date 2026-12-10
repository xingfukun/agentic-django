# Frontend integrations

These URLs assume the app is mounted at `/agents/`. They require the same Django
login and CSRF protection as the existing endpoints. A Run and its Session
belong to one authenticated user. Use a background Django Tasks backend for live
output and approval resume outside the request.

| Method and path | Response or action |
| --- | --- |
| `POST /agents/runs/` | Create a Run from `session_key`, `input` and optional `agent_key`. |
| `GET /agents/runs/<id>/stream/` | Native SSE with stable sequence IDs and `Last-Event-ID` replay. |
| `POST /agents/runs/ui-stream/` | Accept the same creation body and return an AI SDK UI Message Stream. |
| `GET /agents/runs/<id>/ui-stream/` | Replay or reattach to the same AI SDK assistant message. |
| `GET /agents/runs/<id>/approvals/` | Return the current approval batch ID and indexed tool calls. |
| `POST /agents/runs/<id>/approvals/` | Apply one boolean decision per tool and resume the same Run. |
| `POST /agents/runs/<id>/cancel/` | Request cancellation and return the current lifecycle status. |
| `GET /agents/sessions/<key>/runs/` | Return the latest Run inputs, IDs and statuses in chronological order. Default limit is 50 and maximum is 100. |

An approval POST accepts `{"batch_id": "<uuid>", "decisions": [true, false]}`.
The `decisions` array follows the item indexes returned by the server. A stale
batch returns HTTP 409. Refresh the approval state before submitting again.
Cancellation is cooperative. The Run can emit `cancelling` before `cancelled`.
An HTTP disconnect leaves the Run active.

## Native SSE and HTMX

Read the [native SSE contract](native-stream.md) for event names, cursor and
retention behavior. Use `EventSource` to receive typed events. The HTMX example
uses the official SSE extension to listen for `run_status_changed` and request
the Run fragment. It renders selected JSON payloads through DOM text nodes.
The built-in fragment supplies CSRF-protected approval and cancellation forms.

## AI SDK v7 and assistant-ui

The endpoints speak the [AI SDK UI Message Stream protocol](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol).
Use `DefaultChatTransport.prepareSendMessagesRequest` to submit the latest user
input and session key. Read `X-Agent-Run-ID` from the response and use it in
`prepareReconnectToStreamRequest`. The assistant message ID is the Run UUID.
The GET endpoint starts with a reset for the current assistant message and
replays its available history, then follows live events. For cursor-based
reconnects, use Native SSE.

- Text uses protocol text parts. A durable SDK message rebuilds text if
  the transient token buffer has expired; reply ordinals separate reused SDK IDs.
  Final output restores completed Runs whose semantic events are unavailable.
  Structured final output is available as `data-final-output`.
- When a function tool ends a Run through the SDK's `stop_on_first_tool`
  behavior, the tool result stays in its tool part. The final value is also
  available as `data-final-output`, including when tool events have expired.
  Older Runs can recover this distinction when the final provider response
  and its tool result are both retained. A real assistant reply remains a
  text part even if it contains the same text as the tool result.
- Function tools use dynamic tool input, output, approval and denial parts.
  Submit decisions through the approval endpoint. `data-agent-run` carries the
  Run status and the current approval batch, when available. Clients reopening
  earlier paused Runs can look up the current batch with `/approvals/`.
  The example registers a render-only `getWeather` toolkit entry by tool name.
  A hosted model calls the tool, which fetches current Open-Meteo conditions
  after approval. WeatherCard reads the SDK result, and the pending call uses
  the same Django approval endpoint as the generic tool UI.
  The Generative UI scenario registers a Django-backed `present` tool. The
  model chooses the components and their content. The official assistant-ui
  renderer displays the validated tree from the same tool output stream.
- Agent updates use `data-agent-update`. Calls to `apublish_run_data` with a
  protocol-compatible name emit `data-<name>`. The host decides which component
  to render. The example maps `data-card` to an assistant-ui component.
- On completion, `data-agent-usage` carries persisted request and token counts
  when available. The Thread displays the tokens beside each assistant
  message's actions and restores them on refresh.
- A terminal Run ends the stream. Cancellation emits an `abort` part.
  Wire the frontend stop control to `POST /runs/<id>/cancel/` to cancel
  execution on the server. Closing the stream leaves execution running.

Use `GET /sessions/<key>/runs/` to locate recent or active runs after refresh.
The example reconstructs completed messages with `readUIMessageStream` and
attaches the live transport to the active Run. A host can use its own transcript
or the public Session methods for history. Run history remains bounded by the
host's data retention settings.

The [example app](../examples/chat/README.md) uses the official
[assistant-ui Thread](https://www.assistant-ui.com/elements/thread) with the
[AI SDK adapter](https://www.assistant-ui.com/docs/runtimes/ai-sdk/v7). The
adapter sends the Thread's tool decisions to Django once the full batch has
been answered, and its stop callback cancels the server-side Run. The example
registers renderers for Agent changes and SDK structured outputs. The same
session can be opened in its [HTMX SSE](https://htmx.org/extensions/sse/) client
or inspected over Native SSE. See the [interactive scenarios](../examples/chat/README.md#interactive-scenarios)
for the behavior exercised in each client.
