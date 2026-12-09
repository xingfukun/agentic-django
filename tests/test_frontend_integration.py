from __future__ import annotations

import json
from datetime import timedelta
from uuid import UUID

import pytest
from agents import Agent, RunConfig, function_tool
from django.contrib.auth.models import User
from django.http import StreamingHttpResponse
from django.test import Client, override_settings
from django.utils import timezone

from agentic_django.models import AgentRun, AgentSession
from agentic_django.services import execute_run, publish_run_data
from agentic_django.types import JsonObject
from tests.test_runtime_lifecycle import ScriptedModel, _message, _tool_call


def _ui_parts(client: Client, run_id: UUID) -> list[JsonObject]:
    response: object = client.get(f"/runs/{run_id}/ui-stream/")
    assert isinstance(response, StreamingHttpResponse)
    assert response["X-Agent-Run-ID"] == str(run_id)
    return [
        json.loads(line.removeprefix(b"data: "))
        for line in b"".join(response).splitlines()
        if line.startswith(b"data: ") and line != b"data: [DONE]"
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("legacy", [False, True], ids=["recorded-source", "legacy-run"])
def test_ui_stream_displays_a_terminal_tool_result_once(
    client: Client, user: User, monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    @function_tool
    async def finish() -> str:
        return "done"

    def build(key: str) -> Agent[object]:
        return Agent(
            name="tool-only",
            model=ScriptedModel([_tool_call("call_finish", "finish")]),
            tools=[finish],
            tool_use_behavior="stop_on_first_tool",
        )

    monkeypatch.setattr("agentic_django.services.get_agent", build)
    session = AgentSession.objects.create(session_key="tool-only", owner=user)
    run = AgentRun.objects.create(session=session, owner=user, input_payload="finish")
    with override_settings(
        AGENTIC_DJANGO_ENABLE_EVENTS=True,
        AGENTIC_DJANGO_STORE_RAW_RESPONSES=legacy,
        AGENTIC_DJANGO_DEFAULT_RUN_OPTIONS={
            "run_config": RunConfig(tracing_disabled=True)
        },
    ):
        execute_run(str(run.id))
    if legacy:
        AgentRun.objects.filter(pk=run.pk).update(final_output_is_tool=None)

    client.force_login(user)
    parts = _ui_parts(client, run.id)
    assert [part for part in parts if part["type"] == "tool-output-available"] == [
        {"type": "tool-output-available", "toolCallId": "call_finish", "output": "done"}
    ]
    assert [part for part in parts if part["type"] == "text-delta"] == []
    usage = {
        "requests": 1,
        "input_tokens": 2,
        "output_tokens": 1,
        "total_tokens": 3,
    }
    assert [part["data"] for part in parts if part["type"] == "data-agent-usage"] == [
        usage
    ]
    assert client.get(f"/runs/{run.id}/").json()["final_output"] == "done"

    if not legacy:
        run.events.all().delete()
        replayed = _ui_parts(client, run.id)
        assert [part for part in replayed if part["type"] == "text-delta"] == []
        assert {"type": "data-final-output", "data": "done"} in replayed
        assert [
            part["data"] for part in replayed if part["type"] == "data-agent-usage"
        ] == [usage]


@pytest.mark.django_db(transaction=True)
def test_ui_stream_preserves_an_assistant_reply_matching_the_tool_result(
    client: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    @function_tool
    async def finish() -> str:
        return "done"

    def build(key: str) -> Agent[object]:
        return Agent(
            name="tool-and-reply",
            model=ScriptedModel([_tool_call("call_finish", "finish")], [_message()]),
            tools=[finish],
        )

    monkeypatch.setattr("agentic_django.services.get_agent", build)
    session = AgentSession.objects.create(session_key="tool-and-reply", owner=user)
    run = AgentRun.objects.create(session=session, owner=user, input_payload="finish")
    with override_settings(
        AGENTIC_DJANGO_ENABLE_EVENTS=True,
        AGENTIC_DJANGO_DEFAULT_RUN_OPTIONS={
            "run_config": RunConfig(tracing_disabled=True)
        },
    ):
        execute_run(str(run.id))

    client.force_login(user)
    parts = _ui_parts(client, run.id)
    assert [
        part["output"] for part in parts if part["type"] == "tool-output-available"
    ] == ["done"]
    assert [part["delta"] for part in parts if part["type"] == "text-delta"] == ["done"]


@pytest.mark.django_db(transaction=True)
def test_run_controls_and_history_are_owner_scoped(client: Client, user: User) -> None:
    session = AgentSession.objects.create(session_key="protected", owner=user)
    run = AgentRun.objects.create(session=session, owner=user, input_payload="hello")
    approvals = f"/runs/{run.id}/approvals/"
    cancel = f"/runs/{run.id}/cancel/"
    stream = f"/runs/{run.id}/ui-stream/"
    history = "/sessions/protected/runs/"
    client.force_login(User.objects.create_user(username="other-frontend-user"))

    for url in (approvals, stream, history):
        assert client.get(url).status_code == 404
    assert client.post(cancel).status_code == 404
    assert (
        client.post(
            approvals,
            data={"batch_id": str(run.id), "decisions": [True]},
            content_type="application/json",
        ).status_code
        == 404
    )
    run.refresh_from_db()
    assert run.status == AgentRun.Status.PENDING

    client.force_login(user)
    assert client.get(approvals).status_code == 409
    assert client.get(history).json() == {
        "runs": [{"run_id": str(run.id), "status": "pending", "input": "hello"}]
    }
    assert client.post(cancel).json()["status"] == "cancelled"


@pytest.mark.django_db(transaction=True)
def test_ui_stream_recovers_status_and_text_after_retention(
    client: Client, user: User
) -> None:
    session = AgentSession.objects.create(session_key="retention", owner=user)
    run = AgentRun.objects.create(session=session, owner=user, input_payload="hello")
    publish_run_data(owner=user, run_id=run.id, name="retired", data=None)
    run.events.all().delete()
    run.events.create(
        sequence=2,
        event_type="text_delta_batch",
        expires_at=timezone.now() + timedelta(minutes=1),
        payload={
            "deltas": [{"delta": "llo", "item_id": "partial", "content_index": 0}]
        },
    )
    AgentRun.objects.filter(pk=run.pk).update(
        status=AgentRun.Status.COMPLETED,
        last_event_sequence=2,
        final_output="hello",
    )
    client.force_login(user)
    response: object = client.get(f"/runs/{run.id}/ui-stream/")
    assert isinstance(response, StreamingHttpResponse)
    assert response["X-Agent-Run-ID"] == str(run.id)
    parts = [
        json.loads(line.removeprefix(b"data: "))
        for line in b"".join(response).splitlines()
        if line.startswith(b"data: ") and line != b"data: [DONE]"
    ]
    latest_reset = max(
        i for i, part in enumerate(parts) if part["type"] == "reset-step"
    )
    replayed = parts[latest_reset + 1 :]
    assert parts[0] == {"type": "start", "messageId": str(run.id)}
    assert [part["delta"] for part in replayed if part["type"] == "text-delta"] == [
        "hello"
    ]
    assert any(
        part["type"] == "data-agent-run" and part["data"]["status"] == "completed"
        for part in replayed
    )
    assert not any(part["type"] == "data-agent-usage" for part in replayed)
