# Changelog

## Unreleased

- Start Django Agent Runtime from Agentic Django `0.5.1`, retaining the
  `agentic_django` import path, app label and migration history.
- Persist native SDK approval checkpoints, support batches and repeated
  approvals, and resume on the original Run ID and Session.
- Add guarded state transitions, lifecycle events and post-commit signals.
- Add owner-scoped sync and async services for approval and cancellation, and
  configurable timeouts for active SDK execution.
- Validate lifecycle and migration behavior against SQLite and PostgreSQL.
- Recover missing and duplicate task deliveries with database-backed
  reservations and worker leases. Isolate expired executions until cleanup or
  operator release. Verify recovery with real Redis and RQ worker processes.
- Add native SSE for durable run events with replay, heartbeat and retention
  gaps. Add owner-scoped custom data publishing for active Runs.
- Stream SDK text in short-lived batches with optional Redis body storage and
  explicit replay gaps after expiry or eviction.
- Add AI SDK v7 UI Message Stream projection, owner-scoped HTTP approval and
  cancellation, session run history, and assistant-ui and HTMX browser examples.
- Record SDK usage on approval checkpoints and completed Runs. Correlate SDK
  tracing with the Run ID by default, and add host controls for admission,
  HTTP run options and raw response storage.

Earlier releases are documented in the
[upstream release history](https://github.com/btfranklin/agentic-django/releases).
