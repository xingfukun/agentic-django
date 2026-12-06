from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import UUID

import pytest
from agents import Agent, Model, RunConfig, RunContextWrapper, Usage, function_tool
from agents.items import ModelResponse, TResponseOutputItem, TResponseStreamEvent
from asgiref.sync import sync_to_async
from django.contrib.auth.models import User
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import connection, connections, transaction
from django.test import override_settings
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseUsage,
)
from openai.types.responses.response_usage import (
    InputTokensDetails,
    OutputTokensDetails,
)

from agentic_django.models import AgentRun, AgentRunLock, AgentSession
from agentic_django.types import JsonObject
from agentic_django.services import (
    RunStateConflict,
    _reserve_run_slot,
    acancel_agent_run,
    cancel_agent_run,
    execute_run,
    get_run_approvals,
    resolve_run_approvals,
    submit_agent_run,
)
from agentic_django.signals import agent_run_status_changed

_MODEL_OPTIONS = {"run_config": RunConfig(tracing_disabled=True)}


class ScriptedModel(Model):
    """仅替换 provider 的输出；测试使用实际 SDK Runner、工具和 Django 会话。"""

    def __init__(self, *outputs: list[TResponseOutputItem]) -> None:
        self.outputs = deque(outputs)
        self.turn = 0

    async def get_response(self, *args: object, **kwargs: object) -> ModelResponse:
        self.turn += 1
        usage = Usage(requests=1, input_tokens=2, output_tokens=1, total_tokens=3)
        return ModelResponse(self.outputs.popleft(), usage, f"response_{self.turn}")

    async def stream_response(
        self,
        *args: object,
        **kwargs: object,
    ) -> AsyncIterator[TResponseStreamEvent]:
        result = await self.get_response()
        assert result.response_id is not None
        yield ResponseCompletedEvent(
            type="response.completed",
            sequence_number=1,
            response=Response(
                id=result.response_id,
                created_at=0,
                model="test-model",
                object="response",
                output=result.output,
                parallel_tool_calls=True,
                tool_choice="auto",
                tools=[],
                usage=ResponseUsage(
                    input_tokens=result.usage.input_tokens,
                    input_tokens_details=InputTokensDetails.model_validate(
                        {"cached_tokens": 0, "cache_write_tokens": 0}
                    ),
                    output_tokens=result.usage.output_tokens,
                    output_tokens_details=OutputTokensDetails(reasoning_tokens=0),
                    total_tokens=result.usage.total_tokens,
                ),
            ),
        )


def _tool_call(
    call_id: str, name: str, arguments: str = "{}"
) -> ResponseFunctionToolCall:
    """构造实际 SDK 接受的 provider 工具调用。"""
    return ResponseFunctionToolCall(
        type="function_call",
        call_id=call_id,
        name=name,
        arguments=arguments,
    )


def _message() -> ResponseOutputMessage:
    """结束脚本中的一轮 SDK 执行。"""
    return ResponseOutputMessage(
        id="message_done",
        role="assistant",
        status="completed",
        type="message",
        content=[ResponseOutputText(type="output_text", text="done", annotations=[])],
    )


def _resume_context(
    *, run: AgentRun, metadata: JsonObject, owner: AbstractBaseUser
) -> dict[str, str]:
    return {"owner": str(owner.pk)}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize(
    "context_factory", [None, "tests.test_runtime_lifecycle._resume_context"]
)
def test_approval_after_handoff_resumes_same_run_over_multiple_batches(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
    events: bool,
    context_factory: str | None,
) -> None:
    executed: list[int] = []

    @function_tool(needs_approval=True)
    async def record(context: RunContextWrapper[object], value: int) -> str:
        """记录获批工具实际执行的参数。"""
        assert context.context == ({"owner": str(user.pk)} if context_factory else None)
        executed.append(value)
        return str(value)

    root_model = ScriptedModel([_tool_call("handoff", "transfer_to_specialist")])
    specialist_model = ScriptedModel(
        [
            _tool_call("first", "record", '{"value":1}'),
            _tool_call("second", "record", '{"value":2}'),
        ],
        [_tool_call("third", "record", '{"value":3}')],
        [_message()],
    )

    def build(key: str) -> Agent[object]:
        """每次读取快照都重建公开 Agent，以模拟另一进程恢复。"""
        if key == "independent":
            return Agent(name="independent", model=ScriptedModel([_message()]))
        specialist = Agent[object](
            name="specialist", model=specialist_model, tools=[record]
        )
        return Agent(name="entry", model=root_model, handoffs=[specialist])

    monkeypatch.setattr("agentic_django.services.get_agent", build)
    with override_settings(
        AGENTIC_DJANGO_DEFAULT_RUN_OPTIONS=_MODEL_OPTIONS,
        AGENTIC_DJANGO_ENABLE_EVENTS=events,
        AGENTIC_DJANGO_CONCURRENCY_LIMIT=1,
        AGENTIC_DJANGO_CONTEXT_FACTORY=context_factory,
        TASKS={"default": {"BACKEND": "django_tasks.backends.dummy.DummyBackend"}},
    ):
        run = submit_agent_run(
            owner=user,
            session_key="shared",
            agent_key="default",
            input_payload="first turn",
        )
        execute_run(str(run.id))
        run.refresh_from_db()
        assert run.status == AgentRun.Status.WAITING_APPROVAL
        assert run.task_id == "" and run.finished_at is None and run.run_state
        assert run.usage == {
            "requests": 2,
            "input_tokens": 4,
            "output_tokens": 2,
            "total_tokens": 6,
        }
        assert executed == []

        waiting = submit_agent_run(
            owner=user,
            session_key="shared",
            agent_key="independent",
            input_payload="next turn",
        )
        independent = submit_agent_run(
            owner=user,
            session_key="other",
            agent_key="independent",
            input_payload="parallel",
        )
        execute_run(str(waiting.id))
        execute_run(str(independent.id))
        waiting.refresh_from_db()
        independent.refresh_from_db()
        assert waiting.status == AgentRun.Status.PENDING
        assert independent.status == AgentRun.Status.COMPLETED

        first = get_run_approvals(owner=user, run_id=run.id)
        assert {item.agent_name for item in first.items} == {"specialist"}
        assert {item.call_id for item in first.items} == {"first", "second"}
        outsider = User.objects.create_user(username="outsider")
        with pytest.raises(AgentRun.DoesNotExist):
            get_run_approvals(owner=outsider, run_id=run.id)
        with pytest.raises(AgentRun.DoesNotExist):
            cancel_agent_run(owner=outsider, run_id=run.id)
        with pytest.raises(ValueError, match="one boolean"):
            resolve_run_approvals(
                owner=user, run_id=run.id, batch_id=first.id, decisions={}
            )
        decisions = {item.index: item.call_id == "first" for item in first.items}
        resume = resolve_run_approvals(
            owner=user,
            run_id=run.id,
            batch_id=first.id,
            decisions=decisions,
        )
        assert resume.id == run.id and resume.status == AgentRun.Status.PENDING
        execute_run(str(waiting.id))
        waiting.refresh_from_db()
        assert waiting.status == AgentRun.Status.PENDING
        execute_run(str(run.id))
        second = get_run_approvals(owner=user, run_id=run.id)
        assert second.id != first.id and len(second.items) == 1
        assert executed == [1]
        with pytest.raises(RunStateConflict):
            resolve_run_approvals(
                owner=user,
                run_id=run.id,
                batch_id=first.id,
                decisions=decisions,
            )
        resolve_run_approvals(
            owner=user, run_id=run.id, batch_id=second.id, decisions={0: True}
        )
        execute_run(str(run.id))
        run.refresh_from_db()
        assert run.status == AgentRun.Status.COMPLETED and run.final_output == "done"
        assert run.run_state == "" and run.approval_batch is None
        assert run.usage == {
            "requests": 4,
            "input_tokens": 8,
            "output_tokens": 4,
            "total_tokens": 12,
        }
        assert executed == [1, 3]
        assert root_model.turn == 1 and specialist_model.turn == 3
        history = list(run.session.items.values_list("payload", flat=True))
        user_inputs = [
            item
            for item in history
            if isinstance(item, dict) and item.get("role") == "user"
        ]
        assert len(user_inputs) == 1
        states = list(
            run.events.filter(event_type="run_status_changed").values_list(
                "payload", flat=True
            )
        )
        assert [state["status"] for state in states if isinstance(state, dict)] == [
            "pending",
            "running",
            "waiting_approval",
            "pending",
            "running",
            "waiting_approval",
            "pending",
            "running",
            "completed",
        ]
        sequence = list(run.events.values_list("sequence", flat=True))
        assert sequence == list(range(1, len(sequence) + 1))


@pytest.mark.django_db(transaction=True)
def test_cancel_pending_and_notify_only_after_commit(user: User) -> None:
    """取消随数据库撤回，提交后生命周期 Signal 读取到持久化状态。"""
    session = AgentSession.objects.create(session_key="cancel", owner=user)
    run = AgentRun.objects.create(session=session, owner=user, input_payload="input")
    statuses: list[str] = []

    def receiver(sender: object, run_id: UUID, **kwargs: object) -> None:
        statuses.append(AgentRun.objects.get(pk=run_id).status)

    agent_run_status_changed.connect(receiver, weak=False)

    async def cancel_async() -> AgentRun:
        """关闭独立 async 调用打开的 Django 连接。"""
        try:
            return await acancel_agent_run(owner=user, run_id=run.id)
        finally:
            await sync_to_async(connections.close_all)()

    try:
        with transaction.atomic():
            assert cancel_agent_run(owner=user, run_id=run.id).status == "cancelled"
            assert statuses == []
            transaction.set_rollback(True)
        run.refresh_from_db()
        assert run.status == "pending" and not run.events.exists()
        result = asyncio.run(cancel_async())
        assert result.status == "cancelled" and statuses == ["cancelled"]
        assert cancel_agent_run(owner=user, run_id=run.id).status == "cancelled"
        assert statuses == ["cancelled"]
    finally:
        agent_run_status_changed.disconnect(receiver)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("events", [False, True])
def test_active_run_releases_only_after_model_cleanup(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
    cancel: bool,
    events: bool,
) -> None:
    """在独立连接请求取消，或让 deadline 生效；确认 SDK 清理先于释放。"""
    entered = Event()
    cleaned_up = Event()

    class BlockingModel(ScriptedModel):
        async def get_response(self, *args: object, **kwargs: object) -> ModelResponse:
            entered.set()
            try:
                await asyncio.sleep(30)
            finally:
                await asyncio.sleep(0)
                cleaned_up.set()
            return await super().get_response()

    def build(key: str) -> Agent[object]:
        """构造能观察取消顺序的实际 SDK Agent。"""
        return Agent(name="blocking", model=BlockingModel())

    monkeypatch.setattr("agentic_django.services.get_agent", build)
    session = AgentSession.objects.create(session_key="active", owner=user)
    run = AgentRun.objects.create(session=session, owner=user, input_payload="input")

    def worker() -> None:
        try:
            execute_run(str(run.id))
        finally:
            connections.close_all()

    with (
        override_settings(
            AGENTIC_DJANGO_EXECUTION_TIMEOUT=None if cancel else 1,
            AGENTIC_DJANGO_DEFAULT_RUN_OPTIONS=_MODEL_OPTIONS,
            AGENTIC_DJANGO_ENABLE_EVENTS=events,
        ),
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        future = executor.submit(worker)
        assert entered.wait(5)
        if cancel:
            assert cancel_agent_run(owner=user, run_id=run.id).status == "cancelling"
            future.result(timeout=5)
        else:
            with pytest.raises(TimeoutError):
                future.result(timeout=5)
    run.refresh_from_db()
    assert cleaned_up.is_set()
    assert run.status == ("cancelled" if cancel else "failed")
    assert run.finished_at is not None


@pytest.mark.django_db(transaction=True)
def test_concurrent_approval_on_postgresql(
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实行锁竞争只允许一个审批提交，SDK 工具只执行一次。"""
    if connection.vendor != "postgresql":
        pytest.skip("Requires a PostgreSQL test database")
    executed: list[str] = []

    @function_tool(needs_approval=True)
    async def record() -> str:
        """检测重复执行。"""
        executed.append("tool")
        return "tool"

    model = ScriptedModel([_tool_call("first", "record")], [_message()])

    def build(key: str) -> Agent[object]:
        """独立重建 SDK Agent，同时使用可观察的测试模型。"""
        return Agent(name="approval", model=model, tools=[record])

    monkeypatch.setattr("agentic_django.services.get_agent", build)
    with override_settings(
        AGENTIC_DJANGO_DEFAULT_RUN_OPTIONS=_MODEL_OPTIONS,
        TASKS={"default": {"BACKEND": "django_tasks.backends.dummy.DummyBackend"}},
    ):
        run = submit_agent_run(
            owner=user,
            session_key="race",
            agent_key="default",
            input_payload="approve",
        )
        execute_run(str(run.id))
        batch = get_run_approvals(owner=user, run_id=run.id)
        barrier = Barrier(2)

        def resolve() -> bool:
            """让两个独立连接竞争同一批次。"""
            try:
                barrier.wait(timeout=5)
                resolve_run_approvals(
                    owner=user,
                    run_id=run.id,
                    batch_id=batch.id,
                    decisions={0: True},
                )
                return True
            except RunStateConflict:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            decisions = [executor.submit(resolve) for _ in range(2)]
            assert sorted(decision.result(timeout=10) for decision in decisions) == [
                False,
                True,
            ]
        execute_run(str(run.id))
        execute_run(str(run.id))
        assert executed == ["tool"]
        run.refresh_from_db()
        assert run.status == "completed"


@pytest.mark.django_db(transaction=True)
def test_postgresql_enforces_session_and_global_execution_limits(user: User) -> None:
    """暂停的会话不占全局额度，三个连接仍只能领取一个可用槽。"""
    if connection.vendor != "postgresql":
        pytest.skip("Requires a PostgreSQL test database")
    AgentRunLock.objects.create(key="global")
    session = AgentSession.objects.create(session_key="paused", owner=user)
    AgentRun.objects.create(
        session=session, owner=user, status="waiting_approval", input_payload="paused"
    )
    candidates = [
        AgentRun.objects.create(session=session, owner=user, input_payload="next")
    ]
    for key in ("free1", "free2"):
        free_session = AgentSession.objects.create(session_key=key, owner=user)
        candidates.append(
            AgentRun.objects.create(session=free_session, owner=user, input_payload=key)
        )
    barrier = Barrier(len(candidates))

    def reserve(run: AgentRun) -> bool:
        """分别开启独立连接，让数据库解决领取竞争。"""
        try:
            barrier.wait(timeout=5)
            return _reserve_run_slot(run)
        finally:
            connections.close_all()

    with (
        override_settings(AGENTIC_DJANGO_CONCURRENCY_LIMIT=1),
        ThreadPoolExecutor(max_workers=len(candidates)) as executor,
    ):
        blocked, first, second = list(executor.map(reserve, candidates))
    assert not blocked and first != second
    assert AgentRun.objects.filter(status="running").count() == 1
