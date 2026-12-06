# Runtime Core

The public service entry points in `agentic_django.services` work with both
the immediate Django Tasks backend and a worker-backed queue. Existing run and
session URLs, model names, IDs, and Django settings retain their meaning. Hosts
can expose approval and cancellation through their own authenticated endpoints.

## Run states

| Status | Meaning | Execution slot | Session reserved |
| --- | --- | --- | --- |
| `pending` | Waiting for a worker | No | Yes for a queued approval resume |
| `running` | SDK executing | Yes | Yes |
| `waiting_approval` | An SDK checkpoint awaits tool decisions | No | Yes |
| `cancelling` | The worker is stopping SDK work | Yes | Yes |
| `cancelled` | Cancellation settled | No | No |
| `completed` | Final output is available | No | No |
| `failed` | Execution ended with an error or exceeded its deadline | No | No |

## Service API

- `submit_agent_run` and `asubmit_agent_run` create a run and enqueue it after
  commit. Read the row again for the latest state, including after an immediate
  task runs.
- `get_run_approvals(owner=..., run_id=...)` and `aget_run_approvals` return the
  current `ApprovalBatch`. Its `items` expose the call index, SDK call ID,
  agent name, tool name, and arguments.
- `resolve_run_approvals(owner=..., run_id=..., batch_id=..., decisions=...)`
  and `aresolve_run_approvals` accept one boolean per batch item, keyed by its
  index. `True` allows the call and `False` declines it. The original run ID
  and session are reused. A later checkpoint gets its own batch ID. If the
  run or batch has moved on, the service raises `RunStateConflict`.
- `cancel_agent_run(owner=..., run_id=...)` and `acancel_agent_run` request
  cancellation and return the current record. A queued or paused run becomes
  `cancelled` immediately. An executing run becomes `cancelling` until the
  worker exits the SDK. Repeated requests to a cancelling or terminal run
  return its current status.

Approval and cancellation services raise `AgentRun.DoesNotExist` when the ID
is absent or belongs to another owner. Authenticate the caller before invoking
these services and apply the application's access rules for viewing tool
arguments and approving tool effects. Configure approval on the SDK tool, for
example with `@function_tool(needs_approval=True)`.

## Checkpoints, time limits and events

`AGENTIC_DJANGO_EXECUTION_TIMEOUT` accepts a positive integer in seconds, or
`None` for no timeout. The deadline applies to each active SDK execution
segment. Queue time and time waiting for human decisions are outside that
budget. A timeout marks the run failed after the SDK exits. A non-cooperative
tool may delay cancellation. External side effects and partial SDK session
history may already exist when execution stops.

Keep the same registry graph and logical SDK session across a deployment
that resumes checkpoints. The context factory reconstructs live application
context from durable data. Persist any context mutations your application
requires after a pause. Mapping contexts can be part of SDK checkpoints, so
keep credentials out of those mappings. The checkpoint is internal runtime
data and follows the same storage controls as conversation and tool data.

The core tests exercise SDK `0.19.4` and `0.26.2` in separate environments.
They write different snapshot schemas (`1.13` and `1.26`, respectively). Pin
the SDK consistently across workers and drain waiting approvals before a
mixed-version rollout or downgrade unless the target workers have been
verified against the persisted snapshot format.

New transitions append `run_status_changed` events with `previous_status`
and `status`. They persist with the run update even when SDK semantic event
collection is disabled. Subscribe to `agent_run_status_changed` for committed
notifications with `run_id`, `previous_status` and `status`. Existing
`agent_run_event` receivers also receive persisted lifecycle events. Signals
run in the process that writes the change. Existing event polling depends on
`AGENTIC_DJANGO_ENABLE_EVENTS`.

## Usage and tracing

The runtime stores the SDK's cumulative request and token totals when it
persists an approval checkpoint or completes the Run. On resume the SDK
continues counting from its checkpoint. Old rows have `usage=None`.
On a cancellation, failure or lease expiry, the most recent persisted totals
may omit the interrupted slice. Use provider billing records for reconciliation.
See [SDK usage tracking](https://openai.github.io/openai-agents-python/usage/).

The runtime uses the Run UUID as the default SDK trace group. Host settings
can supply a group through `RunConfig.group_id`. Use the same Run UUID to find
the committed lifecycle logs. Configure tracing and sensitive data capture in
the [production guide](production-deployment.md#secrets-logs-and-tracing).

## Upgrading an existing app

Stop runtime workers and pause submissions while upgrading all components.
Apply migration `0004_runtime_lifecycle`. The migration adds checkpoint and
batch fields and extends the existing session uniqueness constraint. It
preserves run IDs, history, and existing status values. Application clients
that enumerate statuses should accept the three added values.

When rolling back to `0003_agentrequestlimit`, stop workers and remove queued
tasks affected by the downgrade. Runs that rely on the new states or a stored
approval batch are marked failed before checkpoint fields are removed. Review
any side effects before manually starting another run.
