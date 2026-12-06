# ADR 0002. Task delivery and Run leases

The run row is the durable record of work. Queues may accept a message before
returning an error, deliver it twice, or lose it. Django Tasks keeps its
configured broker and worker. The runtime reserves a delivery in the database
and enqueues its Run ID and reservation token after commit. A worker can
consume only the current token. An expired reservation can be replaced while
the run is still pending. Backend task IDs remain available for diagnostics.

At claim time one transaction consumes the reservation and establishes a worker
lease. The worker renews its lease during SDK execution. A reconciler fails an
expired execution, returns its global execution slot, and fences late writes.
The session stays reserved until that worker exits the SDK or an operator
confirms the worker stopped and releases the session. This is required for
custom session backends, which may still accept writes from an old process.

Queue delivery is at least once under recovery. The current reservation can be
claimed once. External tool actions have their own commit boundary and may have
completed before a process failed. Expired executions are never automatically
replayed. Applications can use tool-level idempotency or reconcile the external
state before submitting new work.

The reconciler is a management command. Production deployments schedule it in
an existing scheduler and configure a background Django Tasks backend. No
additional runtime service or table is required for this coordination.
