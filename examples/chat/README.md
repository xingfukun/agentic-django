# Django runtime chat example

The example hosts assistant-ui and HTMX on the same authenticated Django
Session. Its offline model can stream text, call a tool that needs approval,
and emit a preview card. Try `upper hello` for approval, `slow hello` for
cancellation, or any other text for a streamed reply.

From the repository root, install the Python development dependencies and
build both browser clients.

```bash
pdm install --group dev --group rq
npm --prefix examples/chat/frontend ci
npm --prefix examples/chat/frontend run build
export DJANGO_SETTINGS_MODULE=examples.chat.settings
pdm run python -m django migrate
pdm run python -m django createsuperuser
pdm run python -m uvicorn examples.chat.asgi:application --port 8127
```

Visit `http://127.0.0.1:8127/` for assistant-ui or add `?mode=htmx` to open
the HTMX client. The default immediate task backend runs each execution in the
request. For live streaming and cancellation during execution, point Django at
a dedicated Redis database and run the worker in a separate terminal. Set the
same environment variables in both processes before starting them.

```bash
export DJANGO_SETTINGS_MODULE=examples.chat.settings
export AGENT_RUNTIME_EXAMPLE_REDIS_URL=redis://127.0.0.1:6379/5
pdm run python -m django rqworker default --job-class django_tasks_rq.Job
```

To use a hosted provider, set `OPENAI_API_KEY` and set
`AGENT_RUNTIME_EXAMPLE_MODEL` to an OpenAI model available to your project.
The browser verification uses the offline model with real Agent SDK execution.

## Browser verification

Choose an isolated Redis database and install Playwright's Chromium or set
`PLAYWRIGHT_CHROMIUM_EXECUTABLE` to a local Chromium-based browser executable.
The test script starts its own ASGI server and RQ worker and uses a disposable
SQLite database. `AGENT_RUNTIME_EXAMPLE_PORT` overrides port 8127.

```bash
(cd examples/chat/frontend && npx playwright install chromium)
export AGENT_RUNTIME_EXAMPLE_REDIS_URL=redis://127.0.0.1:6379/5
pdm run bash examples/chat/verify.sh
```

The example settings enable Django debug mode and local static file serving.
Use your host project's settings and a production static file server for
deployment.
