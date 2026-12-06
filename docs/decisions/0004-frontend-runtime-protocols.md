# ADR 0004. Frontend protocols and runtime control

Keep the run, session and ordered events as the source of truth. An HTTP
adapter maps these events to AI SDK v7 UI Message Stream parts for a single
assistant message per Run. It uses the Run UUID for message identity.
Frontend reconnects replay that message from its beginning. A complete SDK
message event repairs text if temporary deltas have already expired. The
native SSE cursor remains available to clients that manage their own state.

An approval batch and its decisions are written with the state transitions.
The stream can replay a tool's approval request and decision after its
checkpoint is cleared. Clients answer through the Run's owner-scoped endpoint,
then the same Run resumes. A separate POST cancels execution. Closing a stream
or replacing the browser page only disconnects its reader.

The browser integration exposed an SDK resume edge case with a configured
Context Factory. Runtime restoration provides the rebuilt context to
`RunState.from_string`. It passes the resulting state to `Runner` without a
second context override, so the SDK keeps the approval records and usage that
it loaded into the restored context wrapper.

The session state endpoint returns a list of Run descriptors for history and
refresh. Applications can use that projection, read raw SDK session items, or
load their own message history. Installing the runtime requires no JavaScript
dependency or frontend message model.
