from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.http import StreamingHttpResponse
from django.test import Client
from django.utils import timezone

from agentic_django.models import AgentRun, AgentSession, AgentTextBatch
from agentic_django.services import publish_run_data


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
    AgentTextBatch.objects.create(
        run=run,
        sequence=2,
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
