# Native event stream

The runtime serves `GET /runs/<run_id>/stream/` under the mounted app URLs.
Authenticate the request with the host application's Django session. The Run
and its Session must both belong to that user. The existing JSON events URL
remains available for polling.

## Event contract

- The response is UTF-8 `text/event-stream`. Each persisted event contains a
  decimal Run cursor and a JSON object with `sequence`, `event_type`, `payload`
  and `created_at`. `run_status_changed` records advance the lifecycle and
  are always persisted. Set `AGENTIC_DJANGO_ENABLE_EVENTS=True` for tool call,
  tool result, message and agent-update events from the SDK.
- `publish_run_data(owner=..., run_id=..., name=..., data=...)` and
  `apublish_run_data` append persistent `custom_data` events for active Runs.
  The custom name and data are in the JSON payload. Notifications fire after
  commit. Calls against terminal Runs raise `RunStateConflict`.
- The first request may include `?after=N`. Reconnecting clients can send
  `Last-Event-ID: N`, which takes precedence. Both cursors are exclusive and
  belong to a single Run. A reader in another web process can resume from the
  same database without in-process state from the worker.
- A `run_gap` event reports an unavailable inclusive range with
  `from_sequence` and `through_sequence`. Use the run detail and session
  history APIs to rebuild the current UI after history expires. The cursor
  advances through the gap, and future events retain increasing numbers.
- Heartbeat comments keep an idle connection open, including while the Run is
  waiting for approval. A `run_end` event carries the terminal status after
  replay. Clients can close the stream then. Reconnects already at the terminal
  cursor return HTTP 204. `run_end` repeats the latest cursor and is a transport
  message outside the persisted event timeline.

The native endpoint can run on WSGI and ASGI. Prefer ASGI for many live
connections. A WSGI stream occupies a request worker. Configure proxy and load
balancer timeouts to permit heartbeats, and respect the no-buffering header.
See the [SSE standard](https://html.spec.whatwg.org/multipage/server-sent-events.html)
and [Django streaming response guide](https://docs.djangoproject.com/en/6.1/ref/request-response/#streaminghttpresponse).

Migration `0006_ordered_run_events` starts the cursor from the newest retained
event per existing Run. Once migrated, cleanup can delete event rows while the
Run preserves the cursor. This endpoint currently replays semantic and custom
events. Transient provider token streaming is tracked in the
[roadmap](../ROADMAP.md).
