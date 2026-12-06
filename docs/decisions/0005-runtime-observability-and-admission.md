# ADR 0005. SDK usage and host admission

The SDK counts usage across model calls and carries those totals inside its
RunState. Store four cumulative counters with the Django state transition that
commits an approval checkpoint or a final result. A missing value on an existing
Run means the runtime has no usage snapshot. Raw responses and event streams
can expire independently, so counting them would produce inconsistent totals
after approval resume or cleanup.

Django model ownership continues to scope access to existing Runs and Sessions.
An optional host callback can also deny new Runs by owner, agent key and session
key before any runtime side effect. Host applications can restrict HTTP clients
to trusted Run options and omit raw response copies while retaining existing
defaults during upgrade.

SDK tracing uses the Run UUID as its default group. The host controls the
provider, trace data and custom group through SDK configuration.
