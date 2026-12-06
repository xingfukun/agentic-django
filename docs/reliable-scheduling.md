# Reliable scheduling

Keep your configured Django Tasks backend. Production deployments run a real
queue worker and invoke `agentic_django_reconcile_runs` periodically with their
existing scheduler. Redis is needed only when selecting a backend such as RQ.
See [Django Tasks](https://docs.djangoproject.com/en/6.1/topics/tasks/) for the
queue backend and worker boundary.

```bash
python manage.py agentic_django_reconcile_runs
```

## Delivery and failure semantics

1. The database commits the pending Run before enqueuing a task. A delivery
   token identifies a single queue reservation even if the broker sends it
   multiple times or returns an ambiguous enqueue error.
2. Claiming the matching token and acquiring a worker lease happen in the same
   database transaction as the `running` transition. Old deliveries cannot
   consume a newer reservation. The database limits concurrent executing Runs
   globally and reserves individual sessions.
3. The reconciler clears overdue pending reservations and schedules eligible
   pending Runs. This covers a missing task, a lost enqueue response, or a
   process stopping before it records dispatch. A normal enqueue exception can
   still reach the caller after the Run was committed. Reconcile the stored Run
   instead of submitting the same turn again.
4. The worker renews its lease while the SDK executes. The reconciler marks
   expired executions `failed` and releases their global slots. Their sessions
   stay reserved until the original worker exits and completes cleanup, or an
   operator confirms it stopped and explicitly releases the session.

Delivery is **at least once**, with one successful claim per reservation and
one active execution per session. Exactly-once tool effects require the tool
and its external system to share an idempotency or transaction boundary. If
the worker loses contact after starting a tool, that tool's external outcome
may be unknown. Recovery never automatically re-executes an interrupted attempt.
Check provider records or application idempotency keys before submitting new
work that could repeat an effect.

## Settings

| Setting | Default | Behavior |
| --- | --- | --- |
| `AGENTIC_DJANGO_QUEUE_RESERVATION_SECONDS` | `300` | A pending reservation this old can be replaced by the reconciler. Choose a value above normal queue latency. |
| `AGENTIC_DJANGO_WORKER_LEASE_SECONDS` | `60` | The lease is renewed within SDK execution, approximately every third of the lease duration, capped at ten seconds. Use a value that covers normal latency and synchronous worker initialization. |

Run reconciliation on a schedule shorter than the desired recovery latency.
Each pass handles up to 100 expired executions. Multiple invocations are
coordinated by the database. Use synchronized clocks across the hosts.

## Recovering a fenced session

After confirming the original worker process has stopped, review the failed
Run and its side effects. Then release its session with the original UUID.
The failed Run remains in history, and separate pending Runs for the same
session can proceed.

```bash
python manage.py agentic_django_reconcile_runs --release-run RUN_UUID
```

The older `agentic_django_recover_runs` command remains available for offline
maintenance. Stop workers and submissions before calling it. `--mode=requeue
--include-pending` retries pending deliveries and fails interrupted executions.

## Upgrading and rolling back

Stop legacy workers before applying `0005_worker_delivery_leases` and restart
them with the new code. Both the old single-argument task and the new tagged
task can be read by upgraded workers. The database reconciler treats an old
queue reservation as stale based on its last update time. Recover legacy
executions left running without lease fields with the offline command.

For a downgrade, stop workers and the reconciler, verify all fenced workers
have stopped, and purge tagged deliveries from the relevant broker queue.
The reverse migration clears their pending reservations so old dispatch can
schedule those Runs again.
