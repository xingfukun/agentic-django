# Operations and Retention

## Cleanup policy

Configure retention windows in settings:

```python
AGENTIC_DJANGO_CLEANUP_POLICY = {
    "events_days": 7,
    "runs_days": 30,
    "runs_statuses": ["completed", "failed"],
    "sessions_days": 90,
    "sessions_require_empty": True,
    "batch_size": 500,
}
```

Run the cleanup command:

```bash
python manage.py agentic_django_cleanup --dry-run
python manage.py agentic_django_cleanup --events-days 14 --runs-days 60
```

Cleanup locks each batch and checks eligibility again before deletion. Sessions
with pending or session-reserving work are retained, including with nonempty cleanup.
Retention applies only to local database rows. `sessions_require_empty` checks
local runs and items; it does not inspect external history. The host app must
manage retention in an external session backend.

## Run recovery

Schedule the online reconciler in production. It replaces overdue pending
deliveries and fails expired worker leases.

```bash
python manage.py agentic_django_reconcile_runs
```

Use the [recovery guide](../../../docs/reliable-scheduling.md) for lease
settings, session release, and the offline recovery command.

## RQ setup

Install the extra in the host project with
`pdm add "/path/to/django-agent-runtime-checkout[rq]"`. Add
`django_rq` and `django_tasks_rq` to `INSTALLED_APPS`, configure `RQ_QUEUES`, and
set the task backend to `django_tasks_rq.RQBackend`. Start the worker with:

```bash
pdm run python manage.py rqworker default --job-class django_tasks_rq.Job
```

See the repository README for the full settings example.

## Abuse protection

```python
AGENTIC_DJANGO_RATE_LIMIT = "20/m"
AGENTIC_DJANGO_MAX_INPUT_BYTES = 20_000
AGENTIC_DJANGO_MAX_INPUT_ITEMS = 20
```
