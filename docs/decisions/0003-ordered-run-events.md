# ADR 0003. Ordered run events and replay

Allocate event sequence numbers under the Run's database write lock. The run
stores the highest assigned number independently of event retention. Existing
deployments start their counters from their retained event history.

Keep the polling endpoint and persist domain events, such as run state, tool
calls, tool results, agent changes, and host custom data, as `AgentEvent` rows.
Expose SSE as an HTTP adapter over the same records. Any process with access
to the database can serve a replay; a writer and reader need no shared Python
objects. Authentication and owner scoping apply to every replay batch.

Use per-run decimal cursors and honor the browser's `Last-Event-ID` on reconnection.
Emit a range when retention makes records unavailable. A client can rebuild
its display from run status and session history. End the stream after a terminal
run and send heartbeat comments while it has no fresh records.

Serialize SDK text deltas through the event serializer and buffer them into
short batches. Store each batch in `AgentEvent` with a retention deadline;
durable events have no deadline. The JSON history endpoint serves durable
events, and SSE reads the complete timeline. The default stores the batch
body in the database.
An optional Django cache, such as Redis, stores the body outside the database
while the database keeps the ordered receipt. A receipt only becomes visible
when its Run cursor commits. Missing or expired bodies produce explicit gaps.
External frontend protocols can map these events separately.
