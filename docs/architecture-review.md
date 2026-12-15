# Upstream architecture review

## Provenance and baseline

- Upstream is [btfranklin/agentic-django](https://github.com/btfranklin/agentic-django).
  PyPI `0.5.1` corresponds to `v0.5.1` at `7ca157838058d148380848853bf63645c892a616`.
  Fetched `main` at `db378baa981389f978f6297ab859c3ab10362024`. Its two additional
  commits affect release workflows, their tests, and development dependencies.
  The runtime source and database migrations are identical at both refs.
- The stable tag pins Django `6.1` and OpenAI Agents SDK `0.19.4`. The published
  SDK available at the time of review was `0.26.2`. The tag and lockfile are the
  baseline. Use the shipped SDK source when its API differs from the live docs.
- On native ARM64 Python `3.12.16`, PDM installed all 72 dependencies and the
  local distribution using the unchanged upstream lockfile. The full
  `pdm run check` passed Ruff, strict Mypy (59 files), Perfect Doc (17 documents),
  and pytest (259 passed). The same checks passed on Rosetta Python `3.14.7`
  using `PYTHONPATH`, where the locked `cryptography` package could not build.
- The baseline exercises Django with SQLite, real SDK calls against a local
  model in selected cases, the immediate task backend, and concurrent SQLite
  connections plus subprocess scenarios. Its RQ check loads the backend and
  replaces the queue with a test double. It exercises no Redis server.
- GitHub access was verified as `xingfukun`, with read permission on upstream
  and admin permission on the existing `xingfukun/agentic-django` fork.
  The fork uses the existing distribution name and is installed from Git or
  a checkout. The upstream project owns the
  [PyPI distribution](https://pypi.org/project/agentic-django/).

## Findings and decisions

Source line numbers refer to the stable tag. The
[current architecture](architecture.md) describes the working implementation.

| Area | Evidence and current behavior | Risk and decision |
| --- | --- | --- |
| Lifecycle and tool approval | `models.py:77` defines four statuses. `services.py:189–273` claims a run, explicitly fails SDK interruptions, and writes terminal outcomes. Tests cover failure and release of result references. | Persist an SDK `RunState` on the original run and use conditional transitions. Approval decisions apply to a specific interruption batch through SDK `approve` and `reject`. Leave tool and handoff semantics to the SDK. |
| Session and database transactions | `sessions.py:23–118` implements SDK `SessionABC`. Appends, pop, and clear write the parent row before reading history. `(session, sequence)` is unique. SDK owns its session writes. `services.py:70–104` creates the local run and schedules after commit. | Retain ordered writes and the host backend contract. A paused turn must exclude other runs on the same session, including a queued resume. External session writes and provider effects have their own transaction boundaries. |
| Concurrency and migration | `services.py:150–186,286–311` counts running rows under a shared database write lock. Migration `0002` enforces one running run per session. Shared SQLite and PostgreSQL row locking use that common write-first path. | Count running and cancelling attempts against execution limits. Extend the partial uniqueness constraint to every state holding the session. Preserve existing status values, UUIDs, and migration names. Test migrations with existing rows. |
| Tasks and enqueue | `services.py:108–147` reserves a database token and clears reservations on synchronous enqueue errors. `tasks.py:8` submits only the run ID. Nested immediate submissions drain in a loop. | Keep the task entry point. A process may die between commit, broker acceptance, and storing the task ID. Duplicate deliveries currently lack a generation or lease token. Address recovery and fencing in Stage 2. |
| Worker recovery | `services.py:478–505` recovers work manually with workers stopped and has no heartbeat, age or ownership check. Admin requeue has a separate bulk update. | Clearing a row can repeat externally visible tool calls. Default recovery should fail unknown attempts and preserve diagnostic evidence. Stage 2 will distinguish safely redispatchable queued work from in-flight work with uncertain effects. |
| SDK and async | The SDK lock is `0.19.4`; `types.py:171–194` imports sandbox types to build a validated configuration schema. `async_bridge.py:19–176` uses asgiref internals to preserve caller-thread ORM work and a per-process SDK loop. | Preserve the tested bridge for sync workers and offer async service entry points. Use public SDK state and runner APIs. Test the minimum and newest supported SDK, including state schema compatibility and rolling deployment behavior. |
| Stored events and streaming | `services.py:353–476` drains SDK events, assigns sequence values and persists each semantic event. `serializers.py:43` skips raw provider events. The persisted event API polls with an `after` cursor. | Persist lifecycle transitions atomically with status. Serialize appends alongside lifecycle changes so live streams cannot reuse a sequence. Preserve raw token filtering in storage. Stage 3 will add bounded live buffering, SSE reconnect, gap detection and cross-process transport. |
| HTTP and frontend | `urls.py:9–27`, `views.py:37–183` and the run fragment expose authenticated creation, status, event/history polling and HTMX. Endpoint tests cover owner scoping, CSRF and malformed input. | Preserve the polling contracts. Add lifecycle access through owner-scoped services before frontend adapters. Native SSE, AI SDK UI Message Stream and assistant-ui each need their own protocol tests. Keep host message storage optional. |
| Ownership and data | Request-facing views scope reads by owner. `models.py:138` validates the run/session owner match during model validation. The registry, context factory, run configuration, session serializers and cleanup are configurable. | Apply owner scoping to approval/cancellation and keep snapshots out of public responses and default admin fields. Restrict which SDK run options are exposed at the HTTP boundary in a separately reviewed compatibility change. Review retention for paused snapshots, raw outputs and tracing. |
| Tests and publishing | `pyproject.toml` configures strict typing and CI tests Python 3.12–3.14. RQ is optional. `python-publish.yml` publishes on a published GitHub Release. Upstream `main` adds shared pre-release checks and validates archives. | Keep the original suite as a regression gate and add real database, worker and protocol integration coverage by stage. Adapt CI and Trusted Publishing for the independent distribution before any release. Verify wheel, sdist, and clean installs. |

## SDK boundary

The locked SDK exposes `result.to_state()`, `RunState.to_string()`,
`RunState.from_string()`, `RunState.get_interruptions()`, `approve()` and
`reject()`. Pass the original registry agent graph and the same logical
session on resume. An arbitrary snapshot received from a client must never be
deserialized. Snapshots contain model and tool data and require the same
storage protections as conversation history. The locked SDK writes schema
`1.13`. Upgrade and rollback policy must account for snapshots written with a
later schema. [SDK approval guide](https://openai.github.io/openai-agents-python/human_in_the_loop/)

See [ADR 0001](decisions/0001-run-lifecycle.md) for the first implementation
boundary and its tradeoffs.

## Implementation follow-up

- Browser verification reproduced a repeated approval with configured typed
  context. Public `RunState.from_string` restores approvals and usage into its
  context wrapper. Passing the original context again to `Runner.run` or
  `Runner.run_streamed` overrides that wrapper. The worker now resumes with the
  restored wrapper. The lifecycle tests exercise both runner paths.
  [Frontend protocol ADR](decisions/0004-frontend-runtime-protocols.md)
- Token totals come from the SDK and persist with the checkpoint or result.
  Runtime authorization adds a host admission hook at submission. Host settings
  can also restrict HTTP run options and the storage of raw responses.
  [Usage and admission ADR](decisions/0005-runtime-observability-and-admission.md)
