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
  the transient token buffer has expired. The final Run output provides another
  source of text for completed Runs whose semantic events are unavailable.
  Structured final output is available as `data-final-output`.
- Function tools use dynamic tool input, output, approval and denial parts.
  Submit decisions through the approval endpoint. `data-agent-run` carries the
  Run status and the current approval batch, when available. Clients reopening
  earlier paused Runs can look up the current batch with `/approvals/`.
- Agent updates use `data-agent-update`. Calls to `apublish_run_data` with a
  protocol-compatible name emit `data-<name>`. The host decides which component
  to render. The example maps `data-card` to an assistant-ui component.
- A terminal Run ends the stream. Cancellation emits an `abort` part.
  Frontend stop or network abort only closes the response.

Use `GET /sessions/<key>/runs/` to locate recent or active runs after refresh.
The example reconstructs completed messages with `readUIMessageStream` and
attaches the live transport to the active Run. A host can use its own transcript
or the public Session methods for history. Run history remains bounded by the
host's data retention settings.

The [example app](../examples/chat/README.md) uses the actual
[assistant-ui AI SDK adapter](https://www.assistant-ui.com/docs/runtimes/ai-sdk/v7)
and the [HTMX SSE extension](https://htmx.org/extensions/sse/).
