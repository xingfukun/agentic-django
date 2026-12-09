#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
: "${AGENT_RUNTIME_EXAMPLE_REDIS_URL:?Set a Redis URL using a dedicated test database}"
: "${AGENT_RUNTIME_EXAMPLE_MODEL:?Set the hosted Responses model name}"
if [[ -z "${OPENAI_API_KEY:-}" ]]; then
    : "${DASHSCOPE_API_KEY:?Set OPENAI_API_KEY or DASHSCOPE_API_KEY}"
    : "${OPENAI_BASE_URL:?Set the Responses base URL for DASHSCOPE_API_KEY}"
fi

test_dir=$(mktemp -d)
worker_pid=
server_pid=
cleanup() {
    if [[ -n "$server_pid" ]]; then kill "$server_pid" 2>/dev/null || true; fi
    if [[ -n "$worker_pid" ]]; then kill "$worker_pid" 2>/dev/null || true; fi
    wait 2>/dev/null || true
    rm -rf -- "$test_dir"
}
trap cleanup EXIT

export DJANGO_SETTINGS_MODULE=examples.chat.settings
export AGENT_RUNTIME_EXAMPLE_DB="$test_dir/db.sqlite3"
export AGENT_RUNTIME_EXAMPLE_PORT="${AGENT_RUNTIME_EXAMPLE_PORT:-8127}"
npm --prefix examples/chat/frontend run build
python -m django migrate --noinput --verbosity 0
DJANGO_SUPERUSER_PASSWORD=integration-test-password python -m django createsuperuser \
    --noinput --username integration --email integration@example.invalid >/dev/null
python -m django shell -c 'from django.contrib.auth import get_user_model; get_user_model().objects.create_user(username="other-integration", password="other-test-password")' >/dev/null

python -m django rqworker default --job-class django_tasks_rq.Job \
    --worker-class rq.SimpleWorker >"$test_dir/worker.log" 2>&1 &
worker_pid=$!
python -m uvicorn examples.chat.asgi:application --host 127.0.0.1 \
    --port "$AGENT_RUNTIME_EXAMPLE_PORT" >"$test_dir/server.log" 2>&1 &
server_pid=$!
origin="http://127.0.0.1:$AGENT_RUNTIME_EXAMPLE_PORT"
for ((attempt = 0; attempt < 50; attempt++)); do
    if curl --silent --fail "$origin/login/" >/dev/null; then break; fi
    sleep 0.2
done
if ! curl --silent --fail "$origin/login/" >/dev/null \
    || ! kill -0 "$worker_pid" "$server_pid" 2>/dev/null \
    || ! npm --prefix examples/chat/frontend test -- "$@"; then
    tail -n 100 "$test_dir/worker.log" "$test_dir/server.log"
    exit 1
fi
