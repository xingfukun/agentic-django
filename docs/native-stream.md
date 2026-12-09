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
- With SDK events enabled, `text_delta_batch` carries a `deltas` array. Each
  entry includes `delta`, `item_id`, `output_index` and `content_index`.
  Batches share the Run cursor. The worker flushes buffered text before the
  corresponding semantic event and before the execution segment settles.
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
Run preserves the cursor. Migration `0010_store_text_batches_in_agent_event`
adds `AgentEvent.expires_at` and drops the obsolete batch table and its contents.

## Transient text and buffer loss

The worker groups provider text deltas for about 150 milliseconds or up to 64
entries, whichever comes first. The default stores one short-lived database
row per batch in `AgentEvent`. The `/events/` history endpoint serves durable
tool, message, status, and custom events. SDK event persistence and live text
are enabled through `AGENTIC_DJANGO_ENABLE_EVENTS`. The default event
serializer emits `raw_response_event` payloads named `text_delta`; the worker
groups them before writing. Custom serializers can inherit
`TextDeltaEventSerializer` to retain text streaming.

`AGENTIC_DJANGO_TEXT_BUFFER_SECONDS` defaults to `120`. Streams report gaps
after the expiry time. `agentic_django_cleanup` prunes expired text rows even
when semantic retention settings are unset. Configure it to run regularly.

To store transient bodies in Redis, install the `redis` client and configure a
trusted shared Django `RedisCache` on every process, for example:

```python
CACHES["agent_stream"] = {
    "BACKEND": "django.core.cache.backends.redis.RedisCache",
    "LOCATION": "redis://127.0.0.1:6379/2",
}
AGENTIC_DJANGO_STREAM_CACHE_ALIAS = "agent_stream"
```

The database retains ordered receipts, while Redis stores bodies with a TTL.
If a body expires, is evicted, or cannot be read, SSE reports its cursor as a
gap. The reader can still recover completed messages and tools from the
durable run and session records. A worker or database failure before a batch
commits can lose its in-flight text entirely. Resume from the latest durable
message or run result in that case.
