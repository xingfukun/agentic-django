from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.contrib.auth.models import User
from django.db import connection
from django.http import StreamingHttpResponse
from django.test import AsyncClient, Client

from agentic_django.models import AgentRun, AgentSession
from agentic_django.services import (
    apublish_run_data,
    cancel_agent_run,
    publish_run_data,
)


def _stream(response: object) -> StreamingHttpResponse:
    """Django 测试客户端保留真正的流式响应对象。"""
    assert isinstance(response, StreamingHttpResponse)
    return response


@pytest.mark.django_db(transaction=True)
def test_native_stream_recovers_owner_events_and_preserves_cursor_after_cleanup(
    client: Client,
    user: User,
) -> None:
    """保留期删除全部事件后，后续事件仍使用更大的游标。"""
    session = AgentSession.objects.create(session_key="sse", owner=user)
    run = AgentRun.objects.create(session=session, owner=user, input_payload="hello")
    url = f"/runs/{run.pk}/stream/"
    first = publish_run_data(owner=user, run_id=run.pk, name="first", data={"n": 1})
    assert first.sequence == 1
    run.events.all().delete()
    retained = publish_run_data(owner=user, run_id=run.pk, name="second", data={"n": 2})
    assert retained.sequence == 2
    cancel_agent_run(owner=user, run_id=run.pk)

    outsider = User.objects.create_user(username="not-the-owner")
    client.force_login(outsider)
    assert client.get(url).status_code == 404
    with pytest.raises(AgentRun.DoesNotExist):
        publish_run_data(owner=outsider, run_id=run.pk, name="wrong", data=None)

    client.force_login(user)
    assert (
        client.get(url, headers={"Last-Event-ID": "9223372036854775808"}).status_code
        == 400
    )
    response = _stream(client.get(url))
    assert response["Content-Type"] == "text/event-stream"
    history = b"".join(response)
    assert b"id: 1\nevent: run_gap" in history
    assert b'"from_sequence": 1, "through_sequence": 1' in history
    assert b"id: 2\nevent: custom_data" in history
    assert b"id: 3\nevent: run_status_changed" in history
    assert b"id: 3\nevent: run_end" in history

    resumed = _stream(client.get(f"{url}?after=0", headers={"Last-Event-ID": "2"}))
    recovered = b"".join(resumed)
    assert b"event: run_gap" not in recovered and b"event: custom_data" not in recovered
    assert b"id: 3\nevent: run_status_changed" in recovered
    assert client.get(url, headers={"Last-Event-ID": "3"}).status_code == 204


@pytest.mark.django_db(transaction=True)
def test_native_stream_emits_live_events_and_heartbeats_over_asgi(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """用实际的 Django ASGI 请求验证持续连接和断线后从游标继续。"""
    session = AgentSession.objects.create(session_key="asgi-sse", owner=user)
    run = AgentRun.objects.create(
        session=session, owner=user, input_payload="stream me"
    )
    url = f"/runs/{run.pk}/stream/"
    monkeypatch.setattr("agentic_django.streaming._HEARTBEAT_SECONDS", 0.0)

    async def read() -> None:
        client = AsyncClient()
        await client.aforce_login(user)
        response = _stream(await client.get(url))
        assert response.is_async
        stream: AsyncIterator[bytes] = aiter(response)
        try:
            assert await anext(stream) == b": connected\n\n"
            assert await anext(stream) == b": heartbeat\n\n"
            await apublish_run_data(
                owner=user, run_id=run.pk, name="live", data="arrived"
            )
            assert b"id: 1\nevent: custom_data" in await anext(stream)
        finally:
            await sync_to_async(response.close)()

        await sync_to_async(cancel_agent_run)(owner=user, run_id=run.pk)
        resumed = _stream(await client.get(url, headers={"Last-Event-ID": "1"}))
        recovered = b"".join([chunk async for chunk in resumed])
        assert b"event: custom_data" not in recovered
        assert b"id: 2\nevent: run_status_changed" in recovered
        assert b"id: 2\nevent: run_end" in recovered

    async_to_sync(read)()


@pytest.mark.django_db(transaction=True)
def test_postgresql_stream_observes_commits_from_another_process(
    client: Client,
    user: User,
) -> None:
    """SSE 打开后，单独 Python 进程写入事件，读端从数据库收到新数据。"""
    if connection.vendor != "postgresql":
        pytest.skip("Requires a PostgreSQL test database")
    session = AgentSession.objects.create(session_key="process-sse", owner=user)
    run = AgentRun.objects.create(
        session=session, owner=user, input_payload="cross process"
    )
    client.force_login(user)
    response = _stream(client.get(f"/runs/{run.pk}/stream/"))
    frames = iter(response)
    assert next(frames) == b": connected\n\n"
    writer = """
import sys
import django
django.setup()
from django.contrib.auth import get_user_model
from agentic_django.services import cancel_agent_run, publish_run_data
owner = get_user_model().objects.get(pk=sys.argv[1])
publish_run_data(owner=owner, run_id=sys.argv[2], name='writer', data='another process')
cancel_agent_run(owner=owner, run_id=sys.argv[2])
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", writer, str(user.pk), str(run.pk)],
            env={
                **os.environ,
                "DJANGO_SETTINGS_MODULE": "tests.postgres_settings",
                "PGDATABASE": str(connection.settings_dict["NAME"]),
            },
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        event = next(frames)
        assert b"id: 1\nevent: custom_data" in event and b"another process" in event
        assert b"id: 2\nevent: run_status_changed" in next(frames)
        assert b"id: 2\nevent: run_end" in next(frames)
        assert next(frames, None) is None
    finally:
        response.close()
