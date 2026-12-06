# ADR 0001. Run lifecycle and approval checkpoints

## Context

Agentic Django has a local run ID and a database task reservation. The Agents
SDK owns tool approval, conversation updates and handoffs. When the SDK
interrupts, the current runtime fails the run and discards the state. Keeping
a worker alive during human approval would exhaust shared execution capacity.

## Decision

- Use one guarded state transition path. Write the run and its lifecycle event
  in one database transaction. Notify new state-change receivers after commit.
- Keep an SDK-generated checkpoint on the run itself. The application stores
  a new approval batch ID on each pause so a stale decision cannot affect a
  later pause on that run. Apply the submitted decisions to the SDK
  interruptions, then schedule the same run ID after commit.
- Running and cancelling runs consume execution capacity. Waiting runs and
  their queued resumes retain only session exclusivity. Release it once the
  attempt stops or the run ends while paused.
- Continue to pass the SDK the same logical session. Preserve the registry
  graph and reconstruct host context for resumed execution. Record the limits
  of context serialization and SDK version changes in runtime documentation.
- Treat cancellation and deadlines as cooperative. Keep session exclusivity
  until SDK work stops. A cancellation or timeout cannot reverse a completed
  external tool action. Never infer a replay is safe from run status alone.

## Consequences

Existing rows and import paths remain readable. A log of state changes survives
the worker process. Approvals can wait without holding a worker, while new turns
for their conversation wait behind the original turn. SDK state and session
history have separate consistency boundaries. Worker leases and unknown-outcome
recovery require the scheduling work in Stage 2.
