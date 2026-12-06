from __future__ import annotations

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.test import Client, override_settings

from agentic_django.models import AgentRun, AgentSession
from agentic_django.services import asubmit_agent_run


def _staff_agent_policy(
    *, owner: AbstractBaseUser, session_key: str, agent_key: str
) -> bool:
    return isinstance(owner, User) and owner.is_staff and agent_key == "default"


@pytest.mark.django_db(transaction=True)
@override_settings(
    AGENTIC_DJANGO_ACCESS_POLICY="tests.test_access_policy._staff_agent_policy",
    TASKS={"default": {"BACKEND": "django_tasks.backends.dummy.DummyBackend"}},
)
def test_policy_guards_http_and_async_submission(client: Client, user: User) -> None:
    client.force_login(user)
    payload = {"session_key": "restricted", "input": "hello"}
    assert client.post("/runs/", data=payload).status_code == 403
    assert client.post("/runs/ui-stream/", data=payload).status_code == 403
    with pytest.raises(PermissionDenied):
        async_to_sync(asubmit_agent_run)(
            owner=user,
            session_key="restricted",
            agent_key="default",
            input_payload="hello",
        )
    assert not AgentSession.objects.filter(session_key="restricted").exists()

    user.is_staff = True
    user.save(update_fields=["is_staff"])
    result = client.post("/runs/", data=payload)
    assert result.status_code == 200
    assert AgentRun.objects.get(pk=result.json()["run_id"]).owner_id == user.pk


@pytest.mark.django_db()
@override_settings(AGENTIC_DJANGO_ALLOW_HTTP_RUN_OPTIONS=False)
def test_host_can_limit_run_options_to_trusted_settings(
    client: Client, user: User
) -> None:
    client.force_login(user)
    result = client.post(
        "/runs/ui-stream/",
        data={
            "session_key": "restricted",
            "input": "hello",
            "config": {"run_config": {"trace_include_sensitive_data": True}},
        },
        content_type="application/json",
    )
    assert result.status_code == 400
    assert not AgentRun.objects.exists()
