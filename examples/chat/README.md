# Django runtime chat example

The example hosts the official [assistant-ui Thread](https://www.assistant-ui.com/elements/thread)
and HTMX on the same authenticated Django Session. A hosted Responses model
streams text, selects tools and handoffs, and generates typed output through the
Agents SDK. Open **Try a scenario** to prefill a prompt in the Thread.

The React client uses the Radix variant from the
[official Thread registry](https://r.assistant-ui.com/thread.json) and a
shadcn/ui Neutral theme. The registry components are checked in with their MIT
licenses. The example renders incremental text updates directly in the registry
Markdown component. The browser build uses the lockfile and does not fetch
templates.

Set `AGENT_RUNTIME_EXAMPLE_MODEL` in both the web server and the Worker.
Set `OPENAI_API_KEY` in the process that executes model calls. With RQ that
is the Worker. With the Immediate backend that is the web server. For Alibaba
Cloud Model Studio, set `OPENAI_BASE_URL` to your workspace's OpenAI-compatible
Responses base URL in that process and use `DASHSCOPE_API_KEY` or
`OPENAI_API_KEY`. Choose a model that supports
streaming, parallel function calls, and JSON Schema output. Model capabilities
vary by provider and deployment. See the
[Model Studio Responses reference](https://help.aliyun.com/en/model-studio/qwen-api-via-openai-responses).

From the repository root, install dependencies, build the browser clients,
and start the web application with a dedicated Redis database.

```bash
pdm install --group dev --group rq
npm --prefix examples/chat/frontend ci
npm --prefix examples/chat/frontend run build
export DJANGO_SETTINGS_MODULE=examples.chat.settings
export AGENT_RUNTIME_EXAMPLE_REDIS_URL=redis://127.0.0.1:6379/5
pdm run python -m django migrate
pdm run python -m django createsuperuser
pdm run python -m uvicorn examples.chat.asgi:application --port 8127
```

Visit `http://127.0.0.1:8127/` for assistant-ui or add `?mode=htmx` to open
the HTMX client. Run the Worker in a separate terminal with the same provider
and Redis configuration.

```bash
export DJANGO_SETTINGS_MODULE=examples.chat.settings
export AGENT_RUNTIME_EXAMPLE_REDIS_URL=redis://127.0.0.1:6379/5
pdm run python -m django rqworker default --job-class django_tasks_rq.Job
```

## Interactive scenarios

The links use separate Django Sessions by default. Use a fresh `thread` query
parameter to start another attempt, for example
`?scenario=workflow&thread=workflow-2`.

| Scenario | Steps and observable result |
| --- | --- |
| Tool UI | Send `weather Shanghai` and use **Allow**. The model calls `getWeather`, which fetches current [Open-Meteo conditions](https://open-meteo.com/en/docs). The official [WeatherCard](https://www.assistant-ui.com/docs/recipes/tool-ui) displays the SDK result and restores it after refresh. In a fresh thread, use **Deny** to prevent the request. |
| Tool approval | Send `upper hello`, expand the tool call, and select **Allow** or **Deny**. Allow runs the tool and adds a preview card. Deny prevents that effect. Refresh while paused to return to the same approval. |
| Handoff and multiple approvals | Send `workflow hello`. Thread shows the Formatter Agent. The model is instructed to request the first two conversions in one batch. Allow the first and deny the second, then refresh during approval of the final conversion. Only approved tool calls emit cards. |
| Switch between clients | Start in Thread, open **HTMX** for the same session, and submit an approval there. Switch back to Thread or keep it open in another tab to watch the same Run complete. |
| Stream reconnect | Send `stream` and click **Disconnect stream** while text is appearing. Click **Resume generating** in the Thread or **Reconnect** below it. The server keeps executing and the reattached response replays the same assistant message. |
| Session history | Send `remember blue`, refresh, and send `recall`. Compare with `recall` in the other session. The model reads the history supplied by the SDK Session. |
| Session scheduling | Leave one Run waiting for approval. Submit another message from HTMX in that session and inspect the pending Run. A message in the other session can complete while the first waits. Approve the first to release its session queue. |
| Cancellation | Send `slow hello` and click **Stop generating**. Refresh to check the cancelled status. The same button can cancel a Run waiting for approval. |
| Execution timeout | Send `timeout` and wait for the runtime deadline. Inspect the failure, then submit another turn in the same session. `AGENT_RUNTIME_EXAMPLE_TIMEOUT` overrides the default deadline of 60 seconds per active segment. |
| Structured output | Send the prefilled text using the report Agent. It returns a validated SDK output object, which Thread renders as a report. |
| Generative UI | Send the prefilled comparison or request a different arrangement. The model picks and populates official components through the `present` tool. Thread renders the card, facts, and table and restores the same layout after refresh. |
| Access policy | Try the restricted Agent. Django rejects submission before it creates a Run, and Thread displays the error. |

Completed assistant messages show their input, output, and total tokens next to
the message actions when usage is available. **Inspect runs** shows recent
session Runs, usage when available, and an ordered
Native SSE timeline. Disconnect and reconnect the inspector to follow events
after its last cursor. It ignores individual text batches in the list while
advancing the cursor. Reported usage comes from the provider and accumulates
across SDK model calls and approval checkpoints.

## Integration boundaries

| Layer | Demonstrated behavior |
| --- | --- |
| OpenAI Agents SDK | Agent and handoff execution, tools and approval decisions, RunState restoration, Session history, typed outputs, usage accounting |
| Django runtime | Authenticated ownership and host access policy, Run IDs and lifecycle, background scheduling and session isolation, persistent approval and event history, timeout and server cancellation, Native SSE and AI SDK protocol projection |
| Official Thread | Composer, generated message and tool cards, Allow/Deny controls, Stop and Resume controls, message grouping and Markdown |
| Example adapter | Connects Thread actions to Django; submits a complete approval batch; loads history and reattaches to one active Run; registers the `getWeather` Tool UI by tool name and registers separate data renderers for the preview card, Agent updates, and structured reports |

Selections in an incomplete approval batch are local to the current page.
Refreshing restores the pending batch from Django. The Run inspector lists
queued turns alongside the active one. Worker recovery and event retention
are operational scenarios with dedicated [worker recovery](../../tests/test_rq_backend.py)
and [Native SSE](../../tests/test_native_stream.py) integration tests.

The example submits text and owns its history through Django. Attachment
uploads, branching and regeneration, voice, and message feedback would need
their own host integration. The registry component exposes controls according
to the runtime capabilities it receives.

To exercise a named renderer with a hosted model whose Agent exposes
`uppercase`, append `&tool-ui=uppercase` to the Thread URL. Its dedicated
Tool UI displays the SDK tool result using the official result component.
The usual uppercase preview uses the separate Data UI event.

**Generative UI** uses the official assistant-ui vocabulary and renderer
with a Django-backed `present` tool. The Agent generates a read-only tree
from the Card, Text, Fact, and Table components. The SDK validates the tool
arguments and Django persists the result through the existing tool event
stream. The browser renders that result and replays it from Run history.
This example uses the [present format](https://www.assistant-ui.com/docs/tools/generative-ui#what-the-model-emits).

## Browser verification

Choose an isolated Redis database and install Playwright's Chromium or set
`PLAYWRIGHT_CHROMIUM_EXECUTABLE` to a local Chromium-based browser executable.
The test script starts its own ASGI server and RQ worker and uses a disposable
SQLite database. `AGENT_RUNTIME_EXAMPLE_PORT` overrides port 8127. The browser
suite uses the hosted model configured in the shell and may incur API charges.
Keep the production session database and Redis queue separate from tests.

```bash
(cd examples/chat/frontend && npx playwright install chromium)
export AGENT_RUNTIME_EXAMPLE_REDIS_URL=redis://127.0.0.1:6379/5
pdm run bash examples/chat/verify.sh
```

The example settings enable Django debug mode and local static file serving.
Use your host project's settings and a production static file server for
deployment.
