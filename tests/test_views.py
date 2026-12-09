from __future__ import annotations

import json

import pytest
from agents import Agent
from django.contrib.auth.models import User
from django.http.response import HttpResponseBase
from django.test import Client, RequestFactory, override_settings
from django_htmx.http import HTMX_STOP_POLLING

from agentic_django.models import AgentEvent, AgentRun, AgentSession
from agentic_django.types import JsonObject, json_value
from agentic_django.views import RUN_UPDATE_TRIGGER, _enforce_request_limits
from tests.support import RecordingSession


def _trigger_events(response: HttpResponseBase) -> JsonObject:
    value = json_value(json.loads(response["HX-Trigger"]))
    assert isinstance(value, dict)
    return value


@pytest.mark.django_db()
def test_create_run_requires_session_key(client: Client, user: User) -> None:
    client.force_login(user)
    response = client.post("/runs/", {"input": "hello"})
    assert response.status_code == 400


@pytest.mark.django_db()
def test_create_run_requires_input(client: Client, user: User) -> None:
    client.force_login(user)
    response = client.post("/runs/", {"session_key": "thread"})
    assert response.status_code == 400


@pytest.mark.django_db()
def test_create_run_rejects_invalid_json(client: Client, user: User) -> None:
    client.force_login(user)
    response = client.post(
        "/runs/",
        data="{",
        content_type="application/json",
    )
    assert response.status_code == 400


@pytest.mark.django_db()
def test_create_run_rejects_non_object_json(client: Client, user: User) -> None:
    client.force_login(user)
    response = client.post(
        "/runs/",
        data=json.dumps(["not", "a", "dict"]),
        content_type="application/json",
    )
    assert response.status_code == 400


@pytest.mark.django_db()
def test_create_run_json_success(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.views.get_agent_registry",
        lambda: {"default": lambda: Agent[object](name="test")},
    )
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )

    payload = {"session_key": "thread", "input": "hello"}
    response = client.post(
        "/runs/",
        data=json.dumps(payload),
        content_type="application/json",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == AgentRun.Status.PENDING
    assert AgentRun.objects.filter(id=data["run_id"]).exists()


@pytest.mark.django_db()
def test_create_run_uses_session_backend(
    monkeypatch: pytest.MonkeyPatch, client: Client, user: User
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.views.get_agent_registry",
        lambda: {"default": lambda: Agent[object](name="test")},
    )
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )
    RecordingSession.called = False

    payload = {"session_key": "thread", "input": "hello"}
    with override_settings(
        AGENTIC_DJANGO_SESSION_BACKEND="tests.support.RecordingSession"
    ):
        response = client.post(
            "/runs/",
            data=json.dumps(payload),
            content_type="application/json",
        )

    assert response.status_code == 200
    assert RecordingSession.called is True


@pytest.mark.django_db()
def test_create_run_htmx(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.views.get_agent_registry",
        lambda: {"default": lambda: Agent[object](name="test")},
    )
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )

    payload = {"session_key": "thread", "input": "hello"}
    response = client.post(
        "/runs/",
        data=json.dumps(payload),
        content_type="application/json",
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 200
    assert _trigger_events(response) == {RUN_UPDATE_TRIGGER: {}}
    assert b"run-container-" in response.content


@pytest.mark.django_db()
def test_create_run_unknown_agent(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    monkeypatch.setattr("agentic_django.views.get_agent_registry", lambda: {})

    payload = {"session_key": "thread", "input": "hello", "agent_key": "missing"}
    response = client.post(
        "/runs/",
        data=json.dumps(payload),
        content_type="application/json",
    )
    assert response.status_code == 400


@pytest.mark.django_db()
def test_create_run_rate_limited(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.views.get_agent_registry",
        lambda: {"default": lambda: Agent[object](name="test")},
    )
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )

    payload = {"session_key": "thread", "input": "hello"}
    with override_settings(AGENTIC_DJANGO_RATE_LIMIT="1/m"):
        first = client.post(
            "/runs/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        second = client.post(
            "/runs/",
            data=json.dumps(payload),
            content_type="application/json",
        )

    assert first.status_code == 200
    assert second.status_code == 429


@pytest.mark.django_db()
def test_create_run_payload_too_large(client: Client, user: User) -> None:
    client.force_login(user)
    payload = {"session_key": "thread", "input": "x" * 50}
    with override_settings(AGENTIC_DJANGO_MAX_INPUT_BYTES=10):
        response = client.post(
            "/runs/",
            data=json.dumps(payload),
            content_type="application/json",
        )
    assert response.status_code == 413


@pytest.mark.django_db()
def test_create_run_too_many_items(client: Client, user: User) -> None:
    client.force_login(user)
    payload = {
        "session_key": "thread",
        "input": [{"role": "user", "content": "hi"}] * 3,
    }
    with override_settings(AGENTIC_DJANGO_MAX_INPUT_ITEMS=2):
        response = client.post(
            "/runs/",
            data=json.dumps(payload),
            content_type="application/json",
        )
    assert response.status_code == 413


@pytest.mark.django_db()
def test_run_detail_view(client: Client, user: User) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        status=AgentRun.Status.COMPLETED,
        input_payload="hello",
        final_output={"ok": True},
    )
    response = client.get(f"/runs/{run.id}/")
    assert response.status_code == 200
    data = response.json()
    assert data["run_id"] == str(run.id)
    assert data["final_output"] == {"ok": True}


@pytest.mark.django_db()
def test_run_fragment_view(client: Client, user: User) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        status=AgentRun.Status.PENDING,
        input_payload="hello",
    )
    response = client.get(f"/runs/{run.id}/fragment/")
    assert response.status_code == 200
    assert _trigger_events(response) == {RUN_UPDATE_TRIGGER: {}}
    assert b"agent-run__status" in response.content


@pytest.mark.django_db()
def test_run_fragment_pending_includes_polling_attrs(
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        status=AgentRun.Status.PENDING,
        input_payload="hello",
    )

    response = client.get(f"/runs/{run.id}/fragment/")

    assert response.status_code == 200
    assert b"hx-get=" in response.content
    assert b"hx-trigger=" in response.content
    assert b"hx-on::afterSwap=" not in response.content


@pytest.mark.django_db()
def test_run_fragment_completed_removes_polling_attrs(
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        status=AgentRun.Status.COMPLETED,
        input_payload="hello",
    )

    response = client.get(f"/runs/{run.id}/fragment/", HTTP_HX_REQUEST="true")

    assert response.status_code == HTMX_STOP_POLLING
    assert b"hx-get=" not in response.content
    assert b"hx-trigger=" not in response.content
    assert b"hx-on::afterSwap=" not in response.content
    assert b"Completed" in response.content


@pytest.mark.django_db()
def test_run_fragment_completed_non_htmx_returns_200(
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        status=AgentRun.Status.COMPLETED,
        input_payload="hello",
    )

    response = client.get(f"/runs/{run.id}/fragment/")

    assert response.status_code == 200
    assert b"Completed" in response.content


@pytest.mark.django_db()
def test_session_items_view(client: Client, user: User) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    session.items.create(sequence=1, payload={"role": "user", "content": "hello"})
    session.items.create(sequence=2, payload={"role": "assistant", "content": "hi"})

    response = client.get("/sessions/thread/items/?limit=1")
    assert response.status_code == 200
    data = response.json()
    assert data["items"] == [{"role": "assistant", "content": "hi"}]


@pytest.mark.django_db()
def test_session_items_view_htmx(client: Client, user: User) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    session.items.create(sequence=1, payload={"role": "user", "content": "hello"})

    response = client.get("/sessions/thread/items/?limit=1", HTTP_HX_REQUEST="true")

    assert response.status_code == 200
    assert b"agent-conversation__item" in response.content


@pytest.mark.django_db()
@pytest.mark.parametrize("htmx", [False, True])
def test_session_history_preserves_reasoning_summaries(
    client: Client, user: User, htmx: bool,
) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="reasoning", owner=user)
    payload: JsonObject = {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [{"type": "summary_text", "text": "<b>Keep this summary.</b>"}],
    }
    session.items.create(
        sequence=1,
        payload={**payload, "provider_data": {"reasoning_signature": "internal"}},
    )

    response = client.get(
        "/sessions/reasoning/items/", HTTP_HX_REQUEST="true" if htmx else "false"
    )

    assert response.status_code == 200
    if htmx:
        assert b"&lt;b&gt;Keep this summary.&lt;/b&gt;" in response.content
        assert b"ValidatorIterator" not in response.content
    else:
        assert response.json()["items"] == [payload]


@pytest.mark.django_db()
def test_run_events_view(client: Client, user: User) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        status=AgentRun.Status.RUNNING,
        input_payload="hello",
    )
    AgentEvent.objects.create(
        run=run,
        sequence=1,
        event_type="message_output_created",
        payload={"type": "run_item_stream_event", "name": "message_output_created"},
    )
    AgentEvent.objects.create(
        run=run,
        sequence=2,
        event_type="tool_called",
        payload={"type": "run_item_stream_event", "name": "tool_called"},
    )

    with override_settings(AGENTIC_DJANGO_ENABLE_EVENTS=True):
        response = client.get(f"/runs/{run.id}/events/?after=1")

    assert response.status_code == 200
    data = response.json()
    assert data["run_id"] == str(run.id)
    assert data["events"][0]["sequence"] == 2


@pytest.mark.django_db()
@pytest.mark.parametrize("text", ["123", "true", "null", '"quoted"', '["text"]'])
@pytest.mark.parametrize("as_json", [False, True])
def test_create_run_preserves_input_text(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
    text: str,
    as_json: bool,
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )
    payload = {"session_key": "thread", "input": text}
    if as_json:
        response = client.post(
            "/runs/",
            data=json.dumps(payload),
            content_type="application/json",
        )
    else:
        response = client.post("/runs/", data=payload)
    assert response.status_code == 200
    assert AgentRun.objects.get(id=response.json()["run_id"]).input_payload == text


@pytest.mark.django_db()
def test_create_run_preserves_json_context_text(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )
    payload = {"session_key": "thread", "input": "hello", "context": "123"}
    response = client.post(
        "/runs/",
        data=json.dumps(payload),
        content_type="application/json",
    )
    assert response.status_code == 200
    run = AgentRun.objects.get(id=response.json()["run_id"])
    assert run.metadata["context"] == "123"


@pytest.mark.django_db()
@pytest.mark.parametrize(
    "session_key",
    ["thread key", "thread/key", "café", "x" * 256, 123, ["thread"]],
)
def test_create_run_rejects_session_keys_outside_url_contract(
    client: Client,
    user: User,
    session_key: object,
) -> None:
    client.force_login(user)
    response = client.post(
        "/runs/",
        data=json.dumps({"session_key": session_key, "input": "hello"}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert not AgentSession.objects.exists()
    assert not AgentRun.objects.exists()


@pytest.mark.django_db()
@pytest.mark.parametrize("session_key", ["thread_A-123", "x" * 255])
def test_created_session_key_can_retrieve_history(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
    session_key: str,
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )
    response = client.post(
        "/runs/",
        data={"session_key": session_key, "input": "hello"},
    )
    assert response.status_code == 200
    response = client.get(f"/sessions/{session_key}/items/")
    assert response.status_code == 200
    assert response.json() == {"session_key": session_key, "items": []}


@pytest.mark.django_db()
@pytest.mark.parametrize("limit", ["-1", "invalid"])
@pytest.mark.parametrize("endpoint", ["items", "events"])
def test_history_endpoints_reject_invalid_limits(
    client: Client,
    user: User,
    limit: str,
    endpoint: str,
) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        input_payload="hello",
    )
    url = (
        "/sessions/thread/items/" if endpoint == "items" else f"/runs/{run.id}/events/"
    )
    with override_settings(AGENTIC_DJANGO_ENABLE_EVENTS=True):
        response = client.get(url, {"limit": limit})
    assert response.status_code == 400
    assert response.json()["error"] == "limit must be a non-negative integer"


@pytest.mark.django_db()
@pytest.mark.parametrize("endpoint", ["items", "events"])
def test_history_endpoints_accept_zero_limit(
    client: Client,
    user: User,
    endpoint: str,
) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    session.items.create(sequence=1, payload={"role": "user", "content": "hello"})
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        input_payload="hello",
    )
    AgentEvent.objects.create(
        run=run,
        sequence=1,
        event_type="tool_called",
        payload={"name": "tool"},
    )
    url = (
        "/sessions/thread/items/" if endpoint == "items" else f"/runs/{run.id}/events/"
    )
    with override_settings(AGENTIC_DJANGO_ENABLE_EVENTS=True):
        response = client.get(url, {"limit": 0})
    assert response.status_code == 200
    assert response.json()[endpoint] == []


@pytest.mark.django_db()
@pytest.mark.parametrize("agent_key", [["default"], [], {"key": "default"}, 123])
def test_create_run_rejects_invalid_agent_key_type(
    client: Client,
    user: User,
    agent_key: object,
) -> None:
    client.force_login(user)
    response = client.post(
        "/runs/",
        content_type="application/json",
        data=json.dumps(
            {
                "session_key": "thread",
                "input": "hello",
                "agent_key": agent_key,
            }
        ),
    )
    assert response.status_code == 400
    assert response.json()["error"] == "agent_key must be a string"
    assert not AgentRun.objects.exists()


@pytest.mark.django_db()
@pytest.mark.parametrize("authenticated", [False, True])
def test_endpoints_deny_access_to_other_owners(
    client: Client,
    user: User,
    authenticated: bool,
) -> None:
    from django.contrib.auth import get_user_model

    owner = get_user_model().objects.create_user(username="private-owner")
    session = AgentSession.objects.create(owner=owner, session_key="private")
    session.items.create(sequence=1, payload={"content": "private history"})
    run = AgentRun.objects.create(
        owner=owner,
        session=session,
        agent_key="default",
        input_payload="private",
    )
    AgentEvent.objects.create(run=run, sequence=1, event_type="message", payload={})
    if authenticated:
        client.force_login(user)
    with override_settings(AGENTIC_DJANGO_ENABLE_EVENTS=True):
        for url in (
            f"/runs/{run.pk}/",
            f"/runs/{run.pk}/fragment/",
            f"/runs/{run.pk}/events/",
            "/sessions/private/items/",
        ):
            response = client.get(url)
            assert response.status_code == (404 if authenticated else 302)


@pytest.mark.django_db()
def test_anonymous_client_cannot_create_run(client: Client) -> None:
    response = client.post("/runs/", {"session_key": "private", "input": "hi"})
    assert response.status_code == 302
    assert not AgentRun.objects.exists()
    assert not AgentSession.objects.exists()


@pytest.mark.django_db()
def test_run_creation_requires_csrf_token(user: User) -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    response = client.post("/runs/", {"session_key": "private", "input": "hi"})
    assert response.status_code == 403
    assert not AgentRun.objects.exists()


@pytest.mark.django_db()
@pytest.mark.parametrize("endpoint", ["items", "events"])
@pytest.mark.parametrize("limit", [2**63, 10**100])
def test_history_endpoints_reject_limits_outside_database_range(
    client: Client,
    user: User,
    endpoint: str,
    limit: int,
) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    session.items.create(sequence=1, payload={"role": "user", "content": "hello"})
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        input_payload="hello",
    )
    AgentEvent.objects.create(
        run=run,
        sequence=1,
        event_type="message",
        payload={"content": "hello"},
    )
    url = (
        "/sessions/thread/items/" if endpoint == "items" else f"/runs/{run.pk}/events/"
    )
    with override_settings(AGENTIC_DJANGO_ENABLE_EVENTS=True):
        response = client.get(url, {"limit": limit})
    assert response.status_code == 400


@pytest.mark.django_db()
@pytest.mark.parametrize("endpoint", ["items", "events"])
def test_history_endpoints_accept_largest_supported_limit(
    client: Client,
    user: User,
    endpoint: str,
) -> None:
    client.force_login(user)
    session = AgentSession.objects.create(session_key="thread", owner=user)
    session.items.create(sequence=1, payload={"role": "user", "content": "hello"})
    run = AgentRun.objects.create(
        session=session,
        owner=user,
        agent_key="default",
        input_payload="hello",
    )
    AgentEvent.objects.create(
        run=run,
        sequence=1,
        event_type="message",
        payload={"content": "hello"},
    )
    url = (
        "/sessions/thread/items/" if endpoint == "items" else f"/runs/{run.pk}/events/"
    )
    with override_settings(AGENTIC_DJANGO_ENABLE_EVENTS=True):
        response = client.get(url, {"limit": 2**63 - 1})
    assert response.status_code == 200
    assert len(response.json()[endpoint]) == 1


@pytest.mark.django_db()
@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "1e999"])
@pytest.mark.parametrize("field", ["input", "config", "context"])
def test_create_run_rejects_non_finite_json_numbers(
    client: Client,
    user: User,
    value: str,
    field: str,
) -> None:
    client.force_login(user)
    if field == "input":
        body = (
            '{"session_key":"thread","input":[{"role":"user","content":' + value + "}]}"
        )
    else:
        body = (
            '{"session_key":"thread","input":"hello",'
            + json.dumps(field)
            + ':{"value":'
            + value
            + "}}"
        )
    response = client.post("/runs/", data=body, content_type="application/json")
    assert response.status_code == 400
    assert not AgentSession.objects.exists()
    assert not AgentRun.objects.exists()


@pytest.mark.django_db()
@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "1e999"])
@pytest.mark.parametrize("field", ["config", "context"])
def test_create_run_rejects_non_finite_form_json(
    client: Client,
    user: User,
    value: str,
    field: str,
) -> None:
    client.force_login(user)
    response = client.post(
        "/runs/",
        data={
            "session_key": "thread",
            "input": "hello",
            field: '{"value":' + value + "}",
        },
    )
    assert response.status_code == 400
    assert not AgentSession.objects.exists()
    assert not AgentRun.objects.exists()


@pytest.mark.django_db()
@pytest.mark.parametrize("depth", [101, 1001, 10_001])
def test_create_run_rejects_json_beyond_supported_depth(
    client: Client,
    user: User,
    depth: int,
) -> None:
    client.force_login(user)
    body = '{"session_key":"thread","input":' + "[" * depth + "0" + "]" * depth + "}"
    response = client.post("/runs/", data=body, content_type="application/json")
    assert response.status_code == 400
    assert not AgentSession.objects.exists()
    assert not AgentRun.objects.exists()


@pytest.mark.django_db()
@pytest.mark.parametrize("field", ["config", "context"])
def test_create_run_rejects_form_json_beyond_supported_depth(
    client: Client,
    user: User,
    field: str,
) -> None:
    client.force_login(user)
    response = client.post(
        "/runs/",
        data={
            "session_key": "thread",
            "input": "hello",
            field: "[" * 101 + "0" + "]" * 101,
        },
    )
    assert response.status_code == 400
    assert not AgentSession.objects.exists()
    assert not AgentRun.objects.exists()


@pytest.mark.django_db()
@pytest.mark.parametrize("as_json", [False, True])
def test_create_run_accepts_supported_json_depth(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
    as_json: bool,
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )
    depth = 99 if as_json else 100
    context_text = "[" * depth + "0" + "]" * depth
    context = json.loads(context_text)
    payload = {
        "session_key": "thread",
        "input": "hello",
        "context": context if as_json else context_text,
    }
    if as_json:
        response = client.post(
            "/runs/",
            data=json.dumps(payload),
            content_type="application/json",
        )
    else:
        response = client.post("/runs/", data=payload)
    assert response.status_code == 200
    assert AgentRun.objects.get(pk=response.json()["run_id"]).metadata == {
        "context": context,
    }


@pytest.mark.django_db()
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("text", ["NaN", "1e999", "[" * 101 + "0" + "]" * 101])
def test_create_run_keeps_literal_text_during_json_validation(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
    user: User,
    as_json: bool,
    text: str,
) -> None:
    client.force_login(user)
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )
    payload = {
        "session_key": "thread",
        "input": text,
        "context": text if as_json else json.dumps(text),
    }
    if as_json:
        response = client.post(
            "/runs/",
            data=json.dumps(payload),
            content_type="application/json",
        )
    else:
        response = client.post("/runs/", data=payload)
    assert response.status_code == 200
    run = AgentRun.objects.get(pk=response.json()["run_id"])
    assert run.input_payload == text
    assert run.metadata["context"] == text


def test_create_run_limits_owners_with_a_named_primary_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.db import models
    from django.test.utils import isolate_apps

    with isolate_apps():

        class NamedKeyOwner(AbstractBaseUser):
            employee_key = models.CharField(primary_key=True, max_length=80)

            class Meta:
                app_label = "tests"

        owner = NamedKeyOwner(employee_key="employee-1")
        assert not hasattr(owner, "id")
        calls = []

        def reject_request(
            request_owner: object,
            max_calls: int,
            period_seconds: int,
        ) -> bool:
            calls.append((request_owner, max_calls, period_seconds))
            return False

        monkeypatch.setattr("agentic_django.views.admit_request", reject_request)
        request = RequestFactory().post(
            "/runs/",
            {
                "session_key": "thread",
                "input": "hello",
            },
        )
        # The Django plugin uses the default test user for request.user.
        request.user = owner  # type: ignore[assignment]
        with override_settings(AGENTIC_DJANGO_RATE_LIMIT="1/m"):
            response = _enforce_request_limits(request)

    assert response is not None
    assert response.status_code == 429
    assert calls == [(owner, 1, 60)]


@pytest.mark.django_db()
@pytest.mark.parametrize("too_large", [False, True])
def test_multipart_run_size_limit_with_valid_csrf(
    monkeypatch: pytest.MonkeyPatch,
    user: User,
    too_large: bool,
) -> None:
    from django.middleware.csrf import get_token
    from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    csrf_request = RequestFactory().get("/")
    csrf_token = get_token(csrf_request)
    client.cookies["csrftoken"] = csrf_request.META["CSRF_COOKIE"]
    monkeypatch.setattr(
        "agentic_django.services.enqueue_agent_run",
        lambda run_id: None,
    )
    body = encode_multipart(
        BOUNDARY,
        {
            "session_key": "thread",
            "input": "hello",
            "csrfmiddlewaretoken": csrf_token,
        },
    )
    max_bytes = len(body) - (1 if too_large else 0)
    with override_settings(AGENTIC_DJANGO_MAX_INPUT_BYTES=max_bytes):
        response = client.generic(
            "POST",
            "/runs/",
            data=body,
            content_type=MULTIPART_CONTENT,
        )
    assert response.status_code == (413 if too_large else 200)
    assert AgentRun.objects.count() == (0 if too_large else 1)
    assert AgentSession.objects.count() == (0 if too_large else 1)


@pytest.mark.django_db()
def test_create_run_rejects_input_that_does_not_match_sdk_schema(
    client: Client,
    user: User,
) -> None:
    client.force_login(user)
    response = client.post(
        "/runs/",
        data=json.dumps(
            {
                "session_key": "thread",
                "input": [{"role": "unknown", "content": "hello"}],
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert response.json()["error"] == "Input items must match the SDK input schema"
    assert not AgentSession.objects.exists()
    assert not AgentRun.objects.exists()


@pytest.mark.django_db()
@pytest.mark.parametrize("config", [{"temperature": 0.2}, {"max_turns": "two"}])
def test_create_run_rejects_invalid_run_options(
    client: Client,
    user: User,
    config: object,
) -> None:
    client.force_login(user)
    response = client.post(
        "/runs/",
        data=json.dumps({"session_key": "thread", "input": "hello", "config": config}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert not AgentSession.objects.exists()
    assert not AgentRun.objects.exists()
