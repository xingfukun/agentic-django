# Quality And Validation

This repository should stay easy for a future agent to validate without hidden
local knowledge.

## Local Validation

- Install: `pdm install --group dev --group rq`
- Lint: `pdm run lint`
- Type check: `pdm run typecheck`
- Documentation: `pdm run docs`
- Test: `pdm run test`
- Full check: `pdm run check`
- PostgreSQL runtime and migration tests: install `--group postgres`, set
  `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, and `PGPASSWORD` for a disposable
  testing database, then run `pdm run pytest --ds=tests.postgres_settings
  tests/test_runtime_lifecycle.py tests/test_runtime_migration.py`. Django
  uses a separate test database and needs permission to create it. Any local
  or hosted test PostgreSQL server can be used.
- Browser integration: follow the [example verification instructions](../examples/chat/README.md#browser-verification).
  Playwright drives assistant-ui, AI SDK and HTMX through a real Django ASGI
  process and an RQ worker. It accepts a local or CI-provided Redis URL.

`pdm run check` is the canonical before-commit validation command. It runs lint
first, then strict Mypy, the offline documentation check, and the full pytest suite.

## Type Safety

Mypy checks all package code, migrations, tests, and subprocess scenarios. The
Django plugin uses `tests.settings`. The Pydantic plugin checks model constructor
arguments. Strict mode is enabled. Explicit `Any` and types lost through missing
imports are errors. Do not add broad module exclusions or ignore missing imports.

Use SDK types for agents, sessions, input items, and results. Use `JsonValue` and
`JsonObject` from `agentic_django.types` for JSON data. Use `TypedDict` for known
field structures. Accept `object` for an unknown value, then validate and narrow
its type before use. Do not replace a known structure with `dict[str, object]`.

Settings and decoded request data are checked at runtime. The default Session
item serializer validates stored items against the SDK input schema and
preserves SDK-generated `provider_data` for replay. The Session history HTTP
endpoint omits that metadata. Host serializers must implement the protocols
in `agentic_django.serializers`. Their persisted results must be JSON data. The registry checks keys and factories and checks each returned agent.
The host app must keep its agent context type consistent with its context factory.
Python cannot check that relationship across dynamically imported components.

Keep exceptions on individual lines and state their cause:

- The asgiref internal thread handler is untyped. One call exception and one
  return cast preserve its callable's result type. A second exception permits
  `CurrentThreadExecutor`, which implements the executor interface but is not
  the `ThreadPoolExecutor` named by asgiref's annotation.
- The validated SDK `RunConfig` subclass inherits SDK fields that use `Any`.
  One exception permits its generated constructor. JSON configuration is checked
  against the SDK dataclass fields. No package data uses explicit `Any`.
- The SDK error-handler cast applies to dynamic callbacks. Runtime checks
  cannot establish their full Python signatures and annotations.
- The SDK input adapter checks item fields and reads lazy iterables in JSON
  mode. A result cast retains the SDK item type after those fields become lists.
- Tests for custom user models need local assignment exceptions where Django
  stubs resolve the user to the single model in `tests.settings`. The custom
  user test also removes the inherited username field with a local exception.
- The cancelled-model test uses an unreachable `yield` to declare an async
  generator that always raises. One exception marks that required declaration.

## Documentation Check

Install Perfect Doc 0.1.0 or later and place `perfect-doc` on `PATH`. For example,
use `brew install btfranklin/tap/perfect-doc`. CI builds the tagged release with
Cargo. The offline command is `perfect-doc check --offline --no-banner`.

`perfect-doc.toml` checks Markdown sources with GFM and GitHub anchors. Python
package directory links resolve through `__init__.py`. Django templates are not
static documentation; template rendering remains covered by pytest.

## Test Expectations

- Keep tests in `tests/` with `test_*.py` modules.
- Keep the core Python suite deterministic and credential-free. Use the SDK
  execution fixtures for lifecycle and failure-boundary tests. The example and
  its browser suite use a hosted Responses provider.
- Keep isolated subprocess scenarios in `tests/scenarios/` as normal Python
  modules. Launch them with `python -m` so Django setup remains isolated and
  the scenario code remains covered by lint.
- Cover owner-scoped request access, session ordering, event serialization,
  cleanup/recovery commands, and settings validation when those contracts
  change.
- Cover repeated async client calls, concurrent bridge calls, process forks,
  stream cancellation, and large immediate-backend backlogs. Local loopback
  HTTP servers can verify connection reuse without a provider API key.
- Cover custom user models, nullable output fields, malformed JSON, query
  limit overflow, and multipart forms with CSRF checks enabled.
- Test admin action permissions, saves that race with worker completion,
  anonymous and cross-owner requests, cleanup races, and interrupted queue
  submissions. The RQ adapter contract test uses a queue double. The real RQ
  integration test uses an isolated Redis instance and worker processes to
  verify duplicate delivery, heartbeat, and a worker killed after a tool
  side effect. For local validation set `AGENTIC_DJANGO_TEST_REDIS_URL` to a
  dedicated test instance and run `pdm run pytest tests/test_rq_backend.py`.
- For migrations or long-running workflows, include success and failure-path
  regressions.

## CI And Release Shape

- [Python package workflow](../.github/workflows/python-package.yml) runs lint, strict type checks,
  and tests on Python 3.12, 3.13, and 3.14.
- The same workflow runs the offline documentation check in a separate job.
- The PostgreSQL job exercises approvals, concurrent decisions, cancellation,
  session exclusivity, cross-process SSE delivery, and migration against a
  PostgreSQL service.
- The same job runs the RQ integration against a Redis service.
- The stream suite exercises both database-buffered text and Redis-backed text
  using the same temporary Redis service.
- The frontend job builds the example on pull requests. Trusted main builds,
  manual runs on main, and release verification also run Chromium against a
  hosted Responses provider. Configure `EXAMPLE_RESPONSES_API_KEY` as a secret,
  `EXAMPLE_RESPONSES_MODEL` as a repository variable, and
  `EXAMPLE_RESPONSES_BASE_URL` for OpenAI-compatible endpoints.
- The SDK matrix runs the suite on the locked minimum SDK and a focused runtime
  suite against the latest PyPI SDK. Compatibility between checkpoint formats
  is a separate deployment concern described in the [migration guide](migration-guide.md).
- [Verify Release](../.github/workflows/verify-release.yml) runs the CI workflow,
  validates both package archives and installs each in a fresh environment.
- The [draft release workflow](../.github/workflows/create-draft-release.yml)
  prepares a GitHub preview after verification. The
  [publish workflow](../.github/workflows/python-publish.yml) uploads verified
  preview artifacts using PyPI Trusted Publishing. See [Releasing](releasing.md).

## Documentation Drift Rules

- [AGENTS.md](../AGENTS.md) must stay a short routing map. Move durable detail
  into `docs/`.
- [Documentation index](index.md) must link the current architecture, quality,
  release, and skill docs.
- [Architecture](architecture.md) is current truth for package boundaries and runtime
  flow.
- [Releasing](releasing.md) is current truth for tag, release notes, and publishing
  order.
- [Historical design record](../AGENTIC_DJANGO_DESIGN.md) is historical design
  rationale. If it conflicts with [architecture](architecture.md), update the
  current architecture doc and either amend or clearly annotate the historical
  note.
- `skills/agentic-django-integration/references/` should match public README
  examples and implemented package behavior.

`tests/test_repo_legibility.py` enforces core artifact existence, resolved local
links, parsed project configuration, and package dependency direction. It does
not enforce documentation wording.
