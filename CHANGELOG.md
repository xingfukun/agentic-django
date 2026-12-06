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

Earlier releases are documented in the
[upstream release history](https://github.com/btfranklin/agentic-django/releases).
