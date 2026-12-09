# Configuration reference

Set these keys in the host project's Django settings. Dotted paths refer to
Python objects importable by both the web and worker processes.

## Agents, sessions, and serialization

| Setting | Default | Behavior |
| --- | --- | --- |
| `AGENTIC_DJANGO_AGENT_REGISTRY` | Required | Dotted path to a callable returning a mapping of keys to SDK Agent factories. |
| `AGENTIC_DJANGO_DEFAULT_AGENT_KEY` | `"default"` | Selects the HTTP default when no agent key was provided. |
| `AGENTIC_DJANGO_CONTEXT_FACTORY` | `None` | Dotted path to the callable rebuilding application context. |
| `AGENTIC_DJANGO_ACCESS_POLICY` | `None` | Optional dotted path to a boolean submission policy receiving `owner`, `session_key` and `agent_key`. |
| `AGENTIC_DJANGO_SESSION_BACKEND` | `"agentic_django.sessions.DatabaseSession"` | Stores SDK session items. A replacement implements `get_or_create(session_key, owner)` and the SDK Session protocol. |
| `AGENTIC_DJANGO_SESSION_ITEM_SERIALIZER` | `"agentic_django.serializers.SessionItemSerializer"` | Converts SDK session items to and from stored JSON. |
| `AGENTIC_DJANGO_SERIALIZER` | `"agentic_django.serializers.JsonSerializer"` | Serializes final output and SDK responses as JSON. |
| `AGENTIC_DJANGO_EVENT_SERIALIZER` | `"agentic_django.serializers.TextDeltaEventSerializer"` | Serializes supported SDK stream events as JSON, including text deltas for live batching. |
| `AGENTIC_DJANGO_DEFAULT_RUN_OPTIONS` | `{}` | Runner options for every execution. Accepts a constructed SDK `RunConfig` or a validated JSON-shaped configuration. |
| `AGENTIC_DJANGO_ALLOW_HTTP_RUN_OPTIONS` | `True` | Accepts client-supplied `config` in existing HTTP Run submissions. Set `False` to keep options under host control. |
| `AGENTIC_DJANGO_STORE_RAW_RESPONSES` | `True` | Saves the final SDK raw responses on the Run. Set `False` to omit those copies. |

## Execution and transport

| Setting | Default | Behavior |
| --- | --- | --- |
| `TASKS` | Django setting | Chooses the task backend. A worker backend allows execution to continue after the HTTP response begins. |
| `AGENTIC_DJANGO_CONCURRENCY_LIMIT` | CPU count, at least 1 | Caps executing Runs across processes using the runtime database. Use the same value in every worker and web process. |
| `AGENTIC_DJANGO_EXECUTION_TIMEOUT` | `None` | Maximum active seconds per execution segment. Queue and approval wait are outside this deadline. |
| `AGENTIC_DJANGO_QUEUE_RESERVATION_SECONDS` | `300` | Time before the reconciler can replace an unclaimed reservation. |
| `AGENTIC_DJANGO_WORKER_LEASE_SECONDS` | `60` | Time before a worker that stopped renewing its lease can be fenced. |
| `AGENTIC_DJANGO_ENABLE_EVENTS` | `False` | Enables semantic SDK events and live text. Lifecycle events are always recorded. |
| `AGENTIC_DJANGO_TEXT_BUFFER_SECONDS` | `120` | Retention of transient text batches. |
| `AGENTIC_DJANGO_STREAM_CACHE_ALIAS` | `None` | Uses the database for transient bodies. Select a shared Django cache, such as Redis, to store bodies outside the database. |
| `AGENTIC_DJANGO_RATE_LIMIT` | `None` | Optional HTTP submission limit per owner, for example `"20/m"`. Units are `s`, `m`, `h`, and `d`. |
| `AGENTIC_DJANGO_MAX_INPUT_BYTES` | `None` | Optional maximum HTTP submission body in bytes. |
| `AGENTIC_DJANGO_MAX_INPUT_ITEMS` | `None` | Optional maximum number of items in an HTTP input list. |

The [scheduling guide](reliable-scheduling.md) explains lease tuning. The
[native stream guide](native-stream.md) covers replay, expiry and Redis cache
configuration.

## Cleanup

`AGENTIC_DJANGO_CLEANUP_POLICY` accepts the keys `events_days`, `runs_days`,
`sessions_days`, `runs_statuses`, `sessions_require_empty`, and `batch_size`.
By default cleanup leaves semantic history in place and prunes expired text
batches. Set age thresholds in days to enable cleanup for the corresponding
records. Use `agentic_django_cleanup --dry-run` to review the selected policy
and estimated counts before deleting data. Session records, SDK items,
approvals and event payloads can contain application data. Set the retention
policy to match the host application's data access and deletion rules.
