# Django Agent Runtime roadmap

Django Agent Runtime is an independently maintained derivative of Agentic Django.
It runs the OpenAI Agents SDK in Django and retains the existing
`agentic_django` import path, Django app label, and migrations. It is maintained
independently of OpenAI. The upstream MIT license and Git history are retained.

| Stage | Scope | Exit criteria |
| --- | --- | --- |
| 0. Baseline | Record the stable tag, upstream `main`, and existing guarantees. | Unmodified upstream suite and quality checks, source audit, and an independent repository with an `upstream` remote. |
| 1. Runtime Core | Transactional run lifecycle, SDK approval checkpoints, same-run resume, cancel and timeout, service APIs and committed notifications. | Real SDK execution and persistence tests on SQLite and PostgreSQL, covering multiple tools, repeated approval, handoff and cancellation races. |
| 2. Reliable scheduling | Recover abandoned queue reservations, fence worker leases, add heartbeats and stale-attempt handling. | Redis/RQ and database tests across processes, including crash and duplicate delivery. Unknown side effects require operator reconciliation. |
| 3. Events and streaming | Native SSE with durable semantic history and bounded transient token buffering. Cross-process delivery uses default infrastructure and optional Redis. | Replay, ordering, reconnect, heartbeat and buffer-expiry tests across processes. |
| 4. Frontend integrations | Native SSE, AI SDK UI Message Stream, assistant-ui and HTMX adapters and examples. | Real clients exercise text, tools, approvals, generated UI, custom data, history, refresh, reconnect and cancellation. |
| 5. Maintenance and release | SDK compatibility matrix, access policy, observability, retention, migration and deployment guidance, example project, CI and Trusted Publishing. | Full checks, build wheel and sdist, clean-environment installation and explicit release authorization. |

Use independently reviewable commits and run the repository checks and relevant
service-backed integration tests before merging. Review migration and downgrade
behavior with existing data. Track evidence and remaining gaps in the
[upstream architecture review](docs/architecture-review.md).

Publication has its own gate. PyPI name lookup does not reserve a project or
prove that the maintainer has publishing rights.

## Local delivery

The `runtime-core` branch retains the upstream stable history and `upstream`
remote. The architecture review records the upstream baseline. Runtime Core,
scheduling, native streaming, and frontend integration have separate commits.
The [production guide](docs/production-deployment.md) describes the maintenance
interfaces, and the [release guide](docs/releasing.md) describes preview checks.

Local regression coverage includes SQLite, PostgreSQL, worker processes over
Redis/RQ, Chromium clients, and the minimum and current OpenAI Agents SDK.
GitHub repository creation, hosted CI and PyPI identity setup are deferred
under the local-only scope.
