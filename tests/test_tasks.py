from __future__ import annotations

import pytest

from agentic_django.tasks import run_agent_task


@pytest.mark.parametrize("token", ["", "reserved-token"])
def test_run_agent_task_calls_execute_run(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    called: dict[str, str] = {}

    def fake_execute(run_id: str, *, queue_token: str | None = None) -> None:
        called["run_id"] = run_id
        assert queue_token == token

    monkeypatch.setattr("agentic_django.tasks.execute_run", fake_execute)
    if token:
        run_agent_task.call("abc", token)
    else:
        run_agent_task.call("abc")
    assert called["run_id"] == "abc"
