# API reference

The package is installed as `django-agent-runtime`. Imports and the Django app
label use `agentic_django`. The [frontend guide](frontend-integrations.md)
documents the HTTP paths and wire formats.

## Run services

Import these functions from `agentic_django.services`. Each function takes an
authenticated owner supplied by the host. Async variants use the same database
and ownership checks and return the same records.

| Synchronous | Asynchronous | Result |
| --- | --- | --- |
| `submit_agent_run(owner, session_key, agent_key, input_payload, metadata)` | `asubmit_agent_run` | The new `AgentRun`. Arguments are keyword-only, and `metadata` is optional. |
| `get_run_approvals(owner, run_id)` | `aget_run_approvals` | The current `ApprovalBatch`, with the batch UUID and ordered items. |
| `resolve_run_approvals(owner, run_id, batch_id, decisions)` | `aresolve_run_approvals` | The original `AgentRun` with a resume scheduled. `decisions` maps each item index to a boolean. |
| `cancel_agent_run(owner, run_id)` | `acancel_agent_run` | The current `AgentRun` after a cancellation request. |
| `publish_run_data(owner, run_id, name, data)` | `apublish_run_data` | The persisted `AgentEvent`. `data` is a JSON value. |

Run identifiers accept a UUID or UUID string. `AgentRun.DoesNotExist` is
raised for missing or inaccessible runs. `RunStateConflict` indicates that
the run moved on from the requested operation. `InvalidApprovalDecisions`
indicates that the batch did not receive one boolean per tool.

If configured, `AGENTIC_DJANGO_ACCESS_POLICY` runs before submission creates
database records or enqueues work. A false decision raises `PermissionDenied`.
The default HTTP endpoints map it to HTTP 403. That policy controls admission
to new Runs. Existing runs, event streams, session history and approvals use
owner scoping.

`AgentRun.usage` is `None` until the runtime has an SDK usage snapshot. A paused
or completed Run exposes `requests`, `input_tokens`, `output_tokens` and
`total_tokens`. The detail endpoint includes this object when available.
See [usage and tracing](runtime-core.md#usage-and-tracing) for checkpoint behavior.

Submission and approval resume enqueue work on transaction commit. A backend
error during enqueue can reach the caller after the Run was committed. See
[reconciliation](reliable-scheduling.md#delivery-and-failure-semantics) before
submitting the same turn again.

## Session and agent registry

- `agentic_django.sessions.get_session(session_key, owner)` returns an SDK
  `Session`. The SDK's asynchronous methods read, add, pop or clear items.
- `agentic_django.registry.get_agent_registry()` returns the configured mapping
  of string keys to agent factories. `get_agent(agent_key)` builds an SDK
  `Agent` for that key. The runtime calls the factory when it executes or
  restores a Run.
- The context factory receives `run`, `metadata`, and `owner` as keyword
  arguments. Return the context type expected by the Agent and its tools. The
  runtime rebuilds it when restoring a saved SDK checkpoint.

## Signals

Import signals from `agentic_django.signals`. Lifecycle receivers can use the
Run UUID as a correlation ID across worker and web processes.

| Signal | Payload beyond `sender` |
| --- | --- |
| `agent_session_created` | `session` |
| `agent_run_started` | `run` |
| `agent_run_completed` | `run`, `result` |
| `agent_run_failed` | `run`, `exception` |
| `agent_run_status_changed` | `run_id`, `previous_status`, `status` |
| `agent_run_event` | `run`, `event`, `sequence`, `event_type`, `payload` |

Status and event notifications run after the database commit, in the process
that wrote the data. See [lifecycle notifications](architecture.md#lifecycle-notifications)
for receiver error handling.
