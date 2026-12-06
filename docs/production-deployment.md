# Production deployment

Deploy the runtime inside your Django project. The web app, Workers and
maintenance jobs use the same runtime database, `AGENTIC_DJANGO_*` settings,
agent registry and SDK version. Run database migrations before starting the
new processes. Follow the [migration guide](migration-guide.md) for upgrades
with existing Runs or queued deliveries.

## Database and workers

Use PostgreSQL for deployments that need concurrent writers. SQLite is
supported for local and low-concurrency runs. Choose a Django Tasks backend
with separate Workers so web requests can stream while a Run executes.

The optional RQ integration uses the `rq` extra and an isolated Redis database.
Configure the default Django Tasks backend and `RQ_QUEUES` with the same queue
name, then start a Worker with the task backend's job class.

```bash
python manage.py rqworker default --job-class django_tasks_rq.Job
```

Use the platform scheduler to run the database reconciler and retention job.
Run reconciliation more frequently than the recovery time you promise to users.
The [scheduling guide](reliable-scheduling.md) explains worker leases, stale
reservations and operator release of sessions. The
[configuration reference](configuration-reference.md#cleanup) covers cleanup.

```bash
python manage.py agentic_django_reconcile_runs
python manage.py agentic_django_cleanup
```

For valuable external effects, pass an idempotency key from the application's
tool to its provider when that provider supports one. The database fences stale
workers from writing Runtime state. Tool calls outside Django's database
transaction keep their own delivery guarantees.

## HTTP and streaming

Mount runtime URLs beneath the host project's Django authentication and CSRF
middleware. Serve long-lived streams through ASGI. Configure the reverse proxy
to pass frames immediately and keep idle connections open past the native SSE
heartbeat interval. Keep streaming responses outside proxy caches. See the
[native stream contract](native-stream.md) for cursor replay and the
[frontend integration guide](frontend-integrations.md) for client-specific
resume and cancellation behavior.

Use the database-backed text buffer by default. If you choose a shared Redis
cache for text, expired or evicted bodies generate an explicit gap. Durable
semantic history remains in the runtime database under the host retention
policy.

## Secrets, logs and tracing

Use environment variables or the host secret store for provider keys and Redis
credentials. Keep those secrets out of Run metadata, context values that the
SDK may serialize, SDK input, and custom data events. Limit access to the
runtime database, backups and Django admin. Apply the same data-handling rules
to checkpoints, raw responses and session history.

In production use `DEBUG=False`. Runtime status logs include the Run ID and
previous and current status. Use the Run ID to search worker logs and correlate
the matching HTTP state. Review SDK and worker logging configuration before
enabling verbose diagnostics. Set `OPENAI_AGENTS_TRACE_INCLUDE_SENSITIVE_DATA=0`
before starting web and worker processes, or configure an SDK `RunConfig` with
`trace_include_sensitive_data=False`. Set `tracing_disabled=True` if the
deployment requires tracing to be disabled. See the
[OpenAI Agents SDK configuration guide](https://openai.github.io/openai-agents-python/config/).

Set `AGENTIC_DJANGO_ALLOW_HTTP_RUN_OPTIONS=False` when HTTP clients should use
only host-defined Runner options. Set `AGENTIC_DJANGO_STORE_RAW_RESPONSES=False`
to omit response copies when Runs complete. Previously stored copies remain
subject to Run retention. Session history, approval
checkpoints and events have separate storage lifecycles. Connect your host's
agent admission checks through `AGENTIC_DJANGO_ACCESS_POLICY`.
