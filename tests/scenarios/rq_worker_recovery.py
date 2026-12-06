"""用真实 Redis、RQ、SDK 和独立 Worker 进程验证重投与崩溃。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import django
from agents import Agent, RunConfig, function_tool
from django.test import override_settings
from django.utils import timezone

T = TypeVar("T")


def registry() -> dict[str, Callable[[], Agent[object]]]:
    """工具记录一条可观察的外部副作用，崩溃组持续执行直到进程终止。"""

    def build(name: str) -> Agent[object]:
        from tests.test_runtime_lifecycle import ScriptedModel, _message, _tool_call

        @function_tool
        async def mark() -> str:
            """写入不受 Django 数据库事务控制的标记。"""
            with Path(os.environ["AGENTIC_DJANGO_RQ_TEST_EFFECTS"]).open("a") as stream:
                stream.write(f"{name}\n")
            if name == "blocking":
                await asyncio.sleep(60)
            return "recorded"

        model = ScriptedModel([_tool_call(f"call_{name}", "mark")], [_message()])
        return Agent(name=name, model=model, tools=[mark])

    def normal() -> Agent[object]:
        return build("normal")

    def blocking() -> Agent[object]:
        return build("blocking")

    return {"normal": normal, "blocking": blocking}


def _await(check: Callable[[], T | None], timeout: float = 12.0) -> T:
    """等到进程产生具体的数据库或工具结果。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value is not None:
            return value
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for the RQ worker")


def main() -> None:
    """验证旧 delivery 无效、心跳续租、进程崩溃和会话隔离。"""
    os.environ["DJANGO_SETTINGS_MODULE"] = "tests.rq_settings"
    django.setup()

    from django.contrib.auth import get_user_model
    from django.core.management import call_command

    from agentic_django.lifecycle import Status
    from agentic_django.models import AgentRun
    from agentic_django.services import reconcile_agent_runs, submit_agent_run
    from agentic_django.tasks import run_agent_task

    tracing_options = {"run_config": RunConfig(tracing_disabled=True)}
    os.environ["OPENAI_AGENTS_DISABLE_TRACING"] = "1"
    call_command("migrate", verbosity=0, interactive=False)
    owner = get_user_model().objects.create_user(username="rq-user")
    effects = Path(os.environ["AGENTIC_DJANGO_RQ_TEST_EFFECTS"])
    worker_command = [
        sys.executable,
        "-m",
        "django",
        "rqworker",
        "default",
        "--burst",
        "--job-class",
        "django_tasks_rq.Job",
        "--worker-class",
        "rq.SimpleWorker",
    ]

    def submit(session: str, key: str = "normal") -> AgentRun:
        return submit_agent_run(
            owner=owner,
            session_key=session,
            agent_key=key,
            input_payload="record",
        )

    def drain() -> None:
        result = subprocess.run(
            worker_command, capture_output=True, text=True, timeout=20
        )
        assert result.returncode == 0, result.stdout + result.stderr

    with override_settings(AGENTIC_DJANGO_DEFAULT_RUN_OPTIONS=tracing_options):
        first = submit("lost-ack")
        first.refresh_from_db()
        old_token = first.queue_token
        assert old_token and first.task_id
        # 模拟派发过期；保留旧消息，Redis 会真实投递旧、新两份。
        AgentRun.objects.filter(pk=first.pk).update(queue_expires_at=timezone.now())
        assert reconcile_agent_runs().expired_deliveries == 1
        first.refresh_from_db()
        assert first.queue_token and first.queue_token != old_token
        run_agent_task.enqueue(str(first.pk), first.queue_token)
        drain()
        first.refresh_from_db()
        assert first.status == Status.COMPLETED and first.lease_token is None
        assert effects.read_text().splitlines() == ["normal"]

        blocked = submit("shared", "blocking")
        queued = submit("shared")
        with subprocess.Popen(
            worker_command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ) as worker:
            try:
                _await(lambda: True if "blocking" in effects.read_text() else None)
                blocked.refresh_from_db()
                assert blocked.status == Status.RUNNING
                initial_expiry = blocked.lease_expires_at
                assert initial_expiry is not None

                def renewed() -> AgentRun | None:
                    blocked.refresh_from_db()
                    expiry = blocked.lease_expires_at
                    return (
                        blocked
                        if expiry is not None and expiry > initial_expiry
                        else None
                    )

                _await(renewed)
            finally:
                if worker.poll() is None:
                    worker.kill()
                worker.wait(timeout=5)

        def reconcile_expired() -> AgentRun | None:
            reconcile_agent_runs()
            blocked.refresh_from_db()
            return blocked if blocked.status == Status.FAILED else None

        _await(reconcile_expired)
        assert blocked.lease_token is not None
        assert "external outcome" in blocked.error

        independent = submit("unrelated")
        drain()
        queued.refresh_from_db()
        independent.refresh_from_db()
        assert queued.status == Status.PENDING
        assert independent.status == Status.COMPLETED
        assert effects.read_text().splitlines() == ["normal", "blocking", "normal"]

        call_command("agentic_django_reconcile_runs", release_run=blocked.pk)
        drain()
        settled = AgentRun.objects.get(pk=blocked.pk)
        assert settled.status == Status.FAILED and settled.lease_token is None
        assert AgentRun.objects.filter(pk=queued.pk, status=Status.COMPLETED).exists()
        assert effects.read_text().splitlines() == [
            "normal",
            "blocking",
            "normal",
            "normal",
        ]


if __name__ == "__main__":
    main()
