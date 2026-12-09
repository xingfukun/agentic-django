from __future__ import annotations

import asyncio
import logging
import traceback
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from threading import local
from typing import TYPE_CHECKING, Protocol, TypeVar

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser

from agents import Agent, RunConfig, RunContextWrapper, RunState, Runner, Usage
from agents.items import (
    MessageOutputItem,
    TResponseInputItem,
    ToolApprovalItem,
    ToolCallOutputItem,
)
from agents.memory.session import Session
from agents.result import RunResult, RunResultStreaming
from agents.stream_events import (
    RawResponsesStreamEvent,
    RunItemStreamEvent,
    StreamEvent,
)
from asgiref.sync import sync_to_async
from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone
from django.utils.module_loading import import_string
from openai.types.responses import ResponseFunctionToolCall, ResponseTextDeltaEvent

from agentic_django.async_bridge import run_async
from agentic_django.conf import get_concurrency_limit, get_settings
from agentic_django.lifecycle import (
    EXECUTING_STATUSES,
    SESSION_HOLDER,
    Status,
    TERMINAL_STATUSES,
    TransitionFields,
    allocate_event_sequence,
    notify_event,
    record_status,
    store_worker_event,
    transition_run,
)
from agentic_django.live_events import TextDeltaBuffer
from agentic_django.models import AgentEvent, AgentRun, AgentRunLock, AgentSession
from agentic_django.registry import get_agent
from agentic_django.serializers import EventSerializer, Serializer
from agentic_django.sessions import get_session
from agentic_django.signals import (
    agent_run_completed,
    agent_run_failed,
    agent_run_started,
    agent_session_created,
)
from agentic_django.types import (
    JsonObject,
    JsonValue,
    RunOptions,
    json_value,
    run_input,
    run_options,
)

logger = logging.getLogger(__name__)
Result = TypeVar("Result", RunResult, RunResultStreaming)
type RunnerInput = str | list[TResponseInputItem] | RunState[object, Agent[object]]


class _RunCancelled(Exception):
    """Worker 已观察到数据库中的取消请求。"""


class _RunLeaseLost(RuntimeError):
    """Worker 已失去继续使用 Run 的资格。"""


class RunStateConflict(ValueError):
    """Run 已改变，调用方需要读取最新的状态或审批批次。"""


class InvalidApprovalDecisions(ValueError):
    """审批批次中的调用没有得到完整的布尔决定。"""


class RunExecutionTimeout(TimeoutError):
    """SDK 执行切片超过宿主配置的时限。"""


@dataclass(frozen=True)
class PendingApproval:
    """审批展示所需的 SDK 字段，编号只在当前批次内有效。"""

    index: int
    call_id: str | None
    agent_name: str
    tool_name: str | None
    arguments: str | None


@dataclass(frozen=True)
class ApprovalBatch:
    """Run 当前待确认的 SDK 工具调用。"""

    id: uuid.UUID
    items: tuple[PendingApproval, ...]

    def public_data(self) -> JsonObject:
        """保留重播所需的调用标识和展示信息，不返回 SDK 快照。"""
        return {
            "batch_id": str(self.id),
            "items": [
                {
                    "index": item.index,
                    "call_id": item.call_id,
                    "agent_name": item.agent_name,
                    "tool_name": item.tool_name,
                    "arguments": item.arguments,
                }
                for item in self.items
            ],
        }


def _describe_approvals(
    batch_id: uuid.UUID, items: list[ToolApprovalItem]
) -> ApprovalBatch:
    """将 SDK 调用按批次原始顺序映射到审批表单及重播事件。"""
    return ApprovalBatch(
        batch_id,
        tuple(
            PendingApproval(
                index,
                item.call_id,
                item.agent.name,
                item.qualified_name,
                item.arguments,
            )
            for index, item in enumerate(items)
        ),
    )


class _SubmissionState(local):
    pending: deque[tuple[str, str]] | None = None


class StreamTask(Protocol):
    def cancelled(self) -> bool: ...


class EventStream(Protocol):
    @property
    def run_loop_task(self) -> StreamTask | None: ...
    def stream_events(self) -> AsyncIterator[StreamEvent]: ...
    def cancel(self) -> None: ...
    def release_agents(self) -> None: ...


_submission_state = _SubmissionState()


def submit_agent_run(
    *,
    owner: AbstractBaseUser,
    session_key: str,
    agent_key: str,
    input_payload: str | list[TResponseInputItem],
    metadata: JsonObject | None = None,
) -> AgentRun:
    """Create a run from validated input and enqueue it after commit."""
    _authorize_submission(owner=owner, session_key=session_key, agent_key=agent_key)
    validated_input = run_input(input_payload)
    validated_metadata = json_value(metadata if metadata is not None else {})
    assert isinstance(validated_metadata, dict)
    run_options(validated_metadata.get("run_options", {}))
    with transaction.atomic():
        # Lock session reuse before cleanup can check its age and contents.
        AgentSession.objects.filter(
            session_key=session_key,
            owner_id=owner.pk,
        ).update(updated_at=timezone.now())
        # Initialize the configured backend before creating the local run.
        get_session(session_key, owner)
        session, created = AgentSession.objects.get_or_create(
            session_key=session_key,
            owner_id=owner.pk,
        )
        if created:
            agent_session_created.send(sender=AgentSession, session=session)
        run = AgentRun.objects.create(
            session=session,
            owner_id=owner.pk,
            agent_key=agent_key,
            input_payload=json_value(validated_input),
            metadata=validated_metadata,
        )
        record_status(run, None)
        enqueue_agent_run(str(run.id))
    return run


def _authorize_submission(
    *, owner: AbstractBaseUser, session_key: str, agent_key: str
) -> None:
    path = get_settings().access_policy
    if not path:
        return
    policy = import_string(path)
    if not callable(policy):
        raise ImproperlyConfigured("Access policy must be callable")
    allowed: object = policy(owner=owner, session_key=session_key, agent_key=agent_key)
    if not isinstance(allowed, bool):
        raise ImproperlyConfigured("Access policy must return a boolean")
    if not allowed:
        raise PermissionDenied("Access to this agent is denied")


def enqueue_agent_run(run_id: str) -> None:
    def _enqueue() -> None:
        token = str(uuid.uuid4())
        now = timezone.now()
        reserved = AgentRun.objects.filter(
            id=run_id,
            status=Status.PENDING,
            task_id="",
            queue_token="",
        ).update(
            task_id=f"queued:{token}",
            queue_token=token,
            queue_expires_at=now
            + timedelta(seconds=get_settings().queue_reservation_seconds),
            updated_at=now,
        )
        if reserved:
            _enqueue_reserved_runs([(run_id, token)])

    transaction.on_commit(_enqueue)


def _enqueue_reserved_runs(reservations: list[tuple[str, str]]) -> None:
    from agentic_django.tasks import run_agent_task

    pending = _submission_state.pending
    if pending is not None:
        pending.extend(reservations)
        return
    pending = deque(reservations)
    _submission_state.pending = pending
    try:
        while pending:
            run_id, token = pending.popleft()
            try:
                task_result = run_agent_task.enqueue(run_id, token)
            except Exception:
                # Release only reservations that this callback still owns.
                pending.appendleft((run_id, token))
                for pending_id, pending_token in pending:
                    AgentRun.objects.filter(
                        id=pending_id,
                        status=Status.PENDING,
                        queue_token=pending_token,
                    ).update(
                        task_id="",
                        queue_token="",
                        queue_expires_at=None,
                        updated_at=timezone.now(),
                    )
                raise
            # 立即执行后可能已经清除派发预留；只写仍属于本次任务的回执。
            AgentRun.objects.filter(id=run_id).filter(
                Q(queue_token=token, status=Status.PENDING)
                | Q(lease_token=uuid.UUID(token), status__in=EXECUTING_STATUSES)
            ).update(
                task_id=task_result.id,
                updated_at=timezone.now(),
            )
    finally:
        _submission_state.pending = None


def dispatch_pending_runs() -> int:
    limit = get_concurrency_limit()
    enqueued: list[tuple[str, str]] = []
    with _dispatch_lock():
        running_count = AgentRun.objects.filter(status__in=EXECUTING_STATUSES).count()
        available = max(0, limit - running_count)
        if available == 0:
            return 0
        pending_runs = (
            AgentRun.objects.filter(
                status=AgentRun.Status.PENDING,
                task_id="",
                queue_token="",
            )
            .filter(
                ~Exists(
                    AgentRun.objects.filter(
                        SESSION_HOLDER, session_id=OuterRef("session_id")
                    ).exclude(pk=OuterRef("pk"))
                )
            )
            .order_by("created_at", "id")
        )
        if connection.features.has_select_for_update_skip_locked:
            pending_runs = pending_runs.select_for_update(skip_locked=True)
        else:
            pending_runs = pending_runs.select_for_update()
        active_sessions: set[uuid.UUID] = set()
        queue_timeout = timedelta(seconds=get_settings().queue_reservation_seconds)
        while len(enqueued) < available:
            # Fetch one eligible row per slot without loading the full backlog.
            run = pending_runs.exclude(session_id__in=active_sessions).first()
            if run is None:
                break
            active_sessions.add(run.session_id)
            token = str(uuid.uuid4())
            run.task_id = f"queued:{token}"
            run.queue_token = token
            run.queue_expires_at = timezone.now() + queue_timeout
            run.save(
                update_fields=[
                    "task_id",
                    "queue_token",
                    "queue_expires_at",
                    "updated_at",
                ]
            )
            enqueued.append((str(run.id), token))

        if not enqueued:
            return 0

        transaction.on_commit(lambda: _enqueue_reserved_runs(enqueued))
        return len(enqueued)


def execute_run(run_id: str, *, queue_token: str | None = None) -> None:
    """领取指定派发。直接执行仍支持只传 Run ID 的宿主调用。"""
    try:
        run = AgentRun.objects.select_related("session", "owner").get(id=run_id)
    except AgentRun.DoesNotExist:
        if queue_token is None:
            raise
        return
    if run.status != Status.PENDING or (
        queue_token is not None and run.queue_token != queue_token
    ):
        return
    if not _reserve_run_slot(run, queue_token=queue_token):
        _dispatch_after_run(run)
        return

    result: RunResult | RunResultStreaming | None = None
    try:
        agent_run_started.send_robust(sender=AgentRun, run=run)
        serializer = _get_serializer()
        agent = get_agent(run.agent_key)
        session = get_session(run.session.session_key, run.owner)
        run_options = _build_run_options(run)
        context = _build_context(run)
        if get_settings().enable_events:
            result = _run_with_events(
                run=run,
                agent=agent,
                session=session,
                context=context,
                run_options=run_options,
            )
        else:

            async def _run() -> RunResult:
                input = await _runner_input(run, agent, context)
                return await Runner.run(
                    agent,
                    input,
                    session=session,
                    context=None if isinstance(input, RunState) else context,
                    **run_options,
                )

            result = run_async(_monitor_execution, run, _run)
        if result.interruptions:
            if not isinstance(result, (RunResult, RunResultStreaming)):
                raise ValueError("Tool approval requires an SDK result with RunState")
            batch = _describe_approvals(uuid.uuid4(), result.interruptions)
            if not transition_run(
                run,
                Status.RUNNING,
                Status.WAITING_APPROVAL,
                run_state=result.to_state().to_string(),
                approval_batch=batch.id,
                usage=_usage_totals(result.context_wrapper.usage),
                event_data={"approval_batch": batch.public_data()},
                task_id="",
                lease_token=None,
                lease_expires_at=None,
            ):
                _finish_cancelled(run)
        else:
            fields: TransitionFields = {
                "final_output": json_value(serializer.serialize(result.final_output)),
                "final_output_is_tool": _final_output_is_tool(result),
                "raw_responses": (
                    json_value(serializer.serialize(result.raw_responses))
                    if get_settings().store_raw_responses
                    else None
                ),
                "last_response_id": result.last_response_id or "",
                "usage": _usage_totals(result.context_wrapper.usage),
            }
            if _finish_execution(run, Status.COMPLETED, fields):
                agent_run_completed.send_robust(sender=AgentRun, run=run, result=result)
    except _RunCancelled:
        _finish_cancelled(run)
    except Exception as exc:
        logger.exception("Agent run failed", extra={"run_id": str(run.id)})
        if _finish_execution(run, Status.FAILED, {"error": _format_error(exc)}):
            agent_run_failed.send_robust(sender=AgentRun, run=run, exception=exc)
            raise
    finally:
        try:
            if result is not None:
                result.release_agents()
        finally:
            # 只有当前 Worker 已退出 SDK 并清理后才可释放隔离。
            if run.lease_token is not None:
                _release_expired_session(run.pk, lease_token=run.lease_token)
            _dispatch_after_run(run)


def _final_output_is_tool(result: RunResult | RunResultStreaming) -> bool | None:
    """Identify the SDK's tool-only completion from the executed final turn."""
    if (
        not isinstance(result, (RunResult, RunResultStreaming))
        or not result.raw_responses
    ):
        return None
    call_ids = {
        item.call_id
        for item in result.raw_responses[-1].output
        if isinstance(item, ResponseFunctionToolCall)
    }
    for item in reversed(result.new_items):
        if isinstance(item, MessageOutputItem):
            return False
        if isinstance(item, ToolCallOutputItem):
            raw = item.raw_item
            if (
                isinstance(raw, dict)
                and raw.get("type") == "function_call_output"
                and isinstance(call_id := raw.get("call_id"), str)
                and call_id in call_ids
            ):
                if result.last_agent.tool_use_behavior == "stop_on_first_tool":
                    return True
                return None
    return None


def _finish_execution(run: AgentRun, status: Status, fields: TransitionFields) -> bool:
    """提交执行结果。并发取消已先提交时，保留取消结果。"""
    fields["finished_at"] = timezone.now()
    fields["task_id"] = ""
    fields["run_state"] = ""
    fields["approval_batch"] = None
    fields["lease_token"] = None
    fields["lease_expires_at"] = None
    if transition_run(run, Status.RUNNING, status, **fields):
        return True
    _finish_cancelled(run)
    return False


def _finish_cancelled(run: AgentRun) -> None:
    """Worker 停止后释放 Session 所有权与执行额度。"""
    transition_run(
        run,
        Status.CANCELLING,
        Status.CANCELLED,
        finished_at=timezone.now(),
        task_id="",
        run_state="",
        approval_batch=None,
        lease_token=None,
        lease_expires_at=None,
    )


def cancel_agent_run(*, owner: AbstractBaseUser, run_id: uuid.UUID | str) -> AgentRun:
    """提交指定用户的取消请求；重复请求返回最新状态。"""
    runs = AgentRun.objects.filter(
        pk=run_id, owner_id=owner.pk, session__owner_id=owner.pk
    )
    while True:
        run = runs.get()
        status = Status(run.status)
        if status == Status.RUNNING:
            if transition_run(run, status, Status.CANCELLING):
                return run
        elif status in (Status.PENDING, Status.WAITING_APPROVAL):
            if transition_run(
                run,
                status,
                Status.CANCELLED,
                finished_at=timezone.now(),
                task_id="",
                run_state="",
                approval_batch=None,
                queue_token="",
                queue_expires_at=None,
            ):
                transaction.on_commit(lambda: _dispatch_after_run(run))
                return run
        else:
            return run


def _approval_run(owner: AbstractBaseUser, run_id: uuid.UUID | str) -> AgentRun:
    """按 Run 和 Session 的共同所有者读取服务端审批快照。"""
    run = AgentRun.objects.select_related("owner", "session").get(
        pk=run_id,
        owner_id=owner.pk,
        session__owner_id=owner.pk,
    )
    if (
        run.status != Status.WAITING_APPROVAL
        or not run.run_state
        or run.approval_batch is None
    ):
        raise RunStateConflict("The run no longer has pending approvals")
    return run


def get_run_approvals(
    *, owner: AbstractBaseUser, run_id: uuid.UUID | str
) -> ApprovalBatch:
    """读取待审批调用；仅返回展示字段，避免暴露 SDK 快照。"""
    run = _approval_run(owner, run_id)
    assert run.approval_batch is not None
    state = run_async(
        _restore_state, run, get_agent(run.agent_key), _build_context(run)
    )
    return _describe_approvals(run.approval_batch, state.get_interruptions())


def resolve_run_approvals(
    *,
    owner: AbstractBaseUser,
    run_id: uuid.UUID | str,
    batch_id: uuid.UUID,
    decisions: Mapping[int, bool],
) -> AgentRun:
    """提交整个批次的批准或拒绝，并在事务提交后使用原 Run ID 入队。"""
    run = _approval_run(owner, run_id)
    if run.approval_batch != batch_id:
        raise RunStateConflict("The approval batch has changed")
    state = run_async(
        _restore_state, run, get_agent(run.agent_key), _build_context(run)
    )
    items = state.get_interruptions()
    if (
        not items
        or set(decisions) != set(range(len(items)))
        or any(
            type(index) is not int or type(value) is not bool
            for index, value in decisions.items()
        )
    ):
        raise InvalidApprovalDecisions(
            "Supply one boolean decision for each approval in the batch"
        )
    for index, item in enumerate(items):
        if decisions[index]:
            state.approve(item)
        else:
            state.reject(item)
    with transaction.atomic():
        if not transition_run(
            run,
            Status.WAITING_APPROVAL,
            Status.PENDING,
            run_state=state.to_string(),
            event_data={
                "approval_decision": {
                    "batch_id": str(batch_id),
                    "decisions": [decisions[index] for index in range(len(items))],
                },
            },
        ):
            raise RunStateConflict("The approval batch has changed")
        enqueue_agent_run(str(run.pk))
    return run


# 保持 Django 事务及现有同步服务入口一致，供 ASGI 宿主直接 await。
asubmit_agent_run = sync_to_async(submit_agent_run, thread_sensitive=True)
acancel_agent_run = sync_to_async(cancel_agent_run, thread_sensitive=True)
aget_run_approvals = sync_to_async(get_run_approvals, thread_sensitive=True)
aresolve_run_approvals = sync_to_async(resolve_run_approvals, thread_sensitive=True)


async def _monitor_execution(
    run: AgentRun,
    execution: Callable[[], Coroutine[object, object, Result]],
    stop_stream: Callable[[], bool] | None = None,
) -> Result:
    """跨进程观察取消，超时或取消时等待 SDK 子任务退出。"""
    lease = AgentRun.objects.filter(pk=run.pk, lease_token=run.lease_token)
    settings = get_settings()
    lease_duration = timedelta(seconds=settings.worker_lease_seconds)
    heartbeat_interval = min(settings.worker_lease_seconds / 3, 10)
    loop = asyncio.get_running_loop()
    next_heartbeat = loop.time()

    async def check_lease() -> None:
        """轮询取消，并按租约周期续期。已撤销的 Worker 不恢复租约。"""
        nonlocal next_heartbeat
        status = await lease.values_list("status", flat=True).afirst()
        if status == Status.CANCELLING:
            raise _RunCancelled()
        if status != Status.RUNNING:
            raise _RunLeaseLost("The worker lease was revoked.")
        if loop.time() >= next_heartbeat:
            now = timezone.now()
            if not await lease.filter(
                status=Status.RUNNING,
                lease_expires_at__gt=now,
            ).aupdate(lease_expires_at=now + lease_duration):
                raise _RunLeaseLost("The worker lease expired before renewal.")
            next_heartbeat = loop.time() + heartbeat_interval

    await check_lease()
    worker = asyncio.create_task(execution())
    deadline = asyncio.timeout(settings.execution_timeout)
    returned = False
    try:
        async with deadline:
            while True:
                done, _ = await asyncio.wait({worker}, timeout=0.25)
                if done:
                    result = worker.result()
                    returned = True
                    return result
                await check_lease()
    except TimeoutError as exc:
        if deadline.expired():
            raise RunExecutionTimeout("Agent execution timed out.") from exc
        raise
    finally:
        if not worker.done() and (stop_stream is None or not stop_stream()):
            worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        if not returned and not worker.cancelled() and worker.exception() is None:
            worker.result().release_agents()


def _dispatch_after_run(run: AgentRun) -> None:
    try:
        dispatch_pending_runs()
    except Exception:
        logger.exception(
            "Failed to dispatch pending agent runs",
            extra={"run_id": str(run.id)},
        )


def _reserve_run_slot(run: AgentRun, *, queue_token: str | None = None) -> bool:
    """在同一事务内消费派发令牌并领取执行租约。"""
    limit = get_concurrency_limit()
    with _dispatch_lock():
        run.refresh_from_db()
        if run.status != Status.PENDING or (
            queue_token is not None and run.queue_token != queue_token
        ):
            return False
        running_count = AgentRun.objects.filter(status__in=EXECUTING_STATUSES).count()
        if running_count >= limit or (
            AgentRun.objects.filter(SESSION_HOLDER, session_id=run.session_id)
            .exclude(
                pk=run.pk,
            )
            .exists()
        ):
            AgentRun.objects.filter(
                pk=run.pk,
                status=Status.PENDING,
                queue_token=run.queue_token,
            ).update(
                task_id="",
                queue_token="",
                queue_expires_at=None,
                updated_at=timezone.now(),
            )
            return False
        now = timezone.now()
        return transition_run(
            run,
            Status.PENDING,
            Status.RUNNING,
            started_at=run.started_at or now,
            queue_token="",
            queue_expires_at=None,
            lease_token=uuid.UUID(run.queue_token) if run.queue_token else uuid.uuid4(),
            lease_expires_at=now
            + timedelta(seconds=get_settings().worker_lease_seconds),
        )


@contextmanager
def _dispatch_lock() -> Iterator[None]:
    AgentRunLock.objects.get_or_create(key="global")
    with transaction.atomic():
        # Write before reading run state to acquire the SQLite write lock too.
        AgentRunLock.objects.filter(key="global").update(updated_at=timezone.now())
        yield


def _build_run_options(run: AgentRun) -> RunOptions:
    options = get_settings().default_run_options.copy()
    options.update(run_options(run.metadata.get("run_options", {})))
    config = options.get("run_config") or RunConfig()
    if config.group_id is None:
        options["run_config"] = replace(config, group_id=str(run.pk))
    return options


def _usage_totals(usage: Usage) -> JsonObject:
    return {
        "requests": usage.requests,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "total_tokens": usage.total_tokens,
    }


def _build_context(run: AgentRun) -> object:
    context_factory_path = get_settings().context_factory
    if not context_factory_path:
        return None
    context_factory = import_string(context_factory_path)
    result: object = context_factory(run=run, metadata=run.metadata, owner=run.owner)
    return result


async def _runner_input(
    run: AgentRun, agent: Agent[object], context: object
) -> RunnerInput:
    """首次运行读取输入，恢复运行只加载服务端保存的 SDK 快照。"""
    if not run.run_state:
        return run_input(run.input_payload)
    return await _restore_state(run, agent, context)


async def _restore_state(
    run: AgentRun, agent: Agent[object], context: object
) -> RunState[object, Agent[object]]:
    """SDK 重建 Agent 及审批记录，宿主的 Context Factory 重建应用上下文。"""
    # Runner must reuse this wrapper on resume to retain approvals and usage.
    return await RunState.from_string(
        agent,
        run.run_state,
        context_override=RunContextWrapper(context=context),
    )


def publish_run_data(
    *,
    owner: AbstractBaseUser,
    run_id: uuid.UUID | str,
    name: str,
    data: JsonValue,
) -> AgentEvent:
    """向归属该用户的活跃 Run 追加持久化自定义数据。"""
    payload = json_value({"name": name, "data": data})
    with transaction.atomic():
        runs = AgentRun.objects.filter(
            pk=run_id,
            owner_id=owner.pk,
            session__owner_id=owner.pk,
        )
        if not runs.update(id=F("id")):
            raise AgentRun.DoesNotExist
        run = runs.get()
        if run.status in TERMINAL_STATUSES:
            raise RunStateConflict("The run is already terminal")
        event = AgentEvent.objects.create(
            run=run,
            sequence=allocate_event_sequence(run),
            event_type="custom_data",
            payload=payload,
        )
        transaction.on_commit(lambda: notify_event(run, event), robust=True)
    return event


apublish_run_data = sync_to_async(publish_run_data, thread_sensitive=True)


def _format_error(exc: Exception) -> str:
    if isinstance(exc, RunExecutionTimeout):
        return str(exc)
    if django_settings.DEBUG:
        return "".join(traceback.format_exception(exc)).strip()
    return "The agent run failed. Contact support with the run ID."


def _get_serializer() -> Serializer:
    serializer_path = get_settings().serializer
    serializer_cls = import_string(serializer_path)
    serializer: object = serializer_cls()
    if not isinstance(serializer, Serializer):
        raise ValueError("Serializer must define serialize and deserialize")
    return serializer


def _get_event_serializer() -> EventSerializer:
    serializer_path = get_settings().event_serializer
    serializer_cls = import_string(serializer_path)
    serializer: object = serializer_cls()
    if not isinstance(serializer, EventSerializer):
        raise ValueError("Event serializer must define serialize")
    return serializer


def _run_with_events(
    *,
    run: AgentRun,
    agent: Agent[object],
    session: Session,
    context: object,
    run_options: RunOptions,
) -> RunResultStreaming:
    event_serializer = _get_event_serializer()
    starting_sequence = run.last_event_sequence + 1
    stream: RunResultStreaming | None = None

    async def _consume() -> RunResultStreaming:
        nonlocal stream
        input = await _runner_input(run, agent, context)
        result = Runner.run_streamed(
            agent,
            input,
            session=session,
            context=None if isinstance(input, RunState) else context,
            **run_options,
        )
        stream = result
        await _consume_stream_events(
            run=run,
            result=result,
            event_serializer=event_serializer,
            starting_sequence=starting_sequence,
        )
        return result

    def stop() -> bool:
        # SDK 要求 cancel 后继续消费事件，否则会再次取消正在清理的模型任务。
        if stream is None:
            return False
        stream.cancel()
        return True

    return run_async(_monitor_execution, run, _consume, stop)


async def _consume_stream_events(
    *,
    run: AgentRun,
    result: EventStream,
    event_serializer: EventSerializer,
    starting_sequence: int,
) -> None:
    sequence = starting_sequence
    events = result.stream_events()
    text = TextDeltaBuffer(run)
    try:
        async for event in events:
            payload = _serialize_event(event_serializer, event)
            if payload is None:
                continue
            if (
                isinstance(event, RawResponsesStreamEvent)
                and isinstance(event.data, ResponseTextDeltaEvent)
                and payload.get("name") == "text_delta"
            ):
                await text.add(payload)
                continue
            await text.flush()
            stored_event = AgentEvent(
                run=run,
                sequence=sequence,
                event_type=_event_type(event),
                payload=payload,
            )
            await sync_to_async(_persist_event, thread_sensitive=True)(
                run,
                stored_event,
            )
            sequence += 1
        await text.flush()
        task = result.run_loop_task
        if task is not None and task.cancelled():
            raise RuntimeError("The agent stream was cancelled before completion.")
        if (
            isinstance(result, RunResultStreaming)
            and result.run_loop_exception is not None
        ):
            raise result.run_loop_exception
    except BaseException:
        result.cancel()
        try:
            close = getattr(events, "aclose", None)
            if close is not None:
                await close()
        except BaseException:
            logger.exception(
                "Failed to close agent event stream",
                extra={"run_id": str(run.id)},
            )
        finally:
            if (
                isinstance(result, RunResultStreaming)
                and result.run_loop_task is not None
            ):
                await asyncio.gather(result.run_loop_task, return_exceptions=True)
            await text.flush()
            result.release_agents()
        raise


def _persist_event(run: AgentRun, event: AgentEvent) -> None:
    if not store_worker_event(run, event):
        raise _RunLeaseLost(
            "The worker lease was revoked before an event could be stored."
        )
    notify_event(run, event)


def _serialize_event(
    event_serializer: EventSerializer,
    event: StreamEvent,
) -> JsonObject | None:
    try:
        serialized = event_serializer.serialize(event)
        if serialized is None:
            return None
        payload = json_value(serialized)
        if not isinstance(payload, dict):
            raise ValueError("An event serializer must return a JSON object or None")
        return payload
    except Exception:  # noqa: BLE001
        logger.exception(
            "Failed to serialize stream event",
            extra={"event_type": type(event).__name__},
        )
    return None


def _event_type(event: StreamEvent) -> str:
    if isinstance(event, RunItemStreamEvent):
        return event.name
    return event.type


@dataclass(frozen=True)
class ReconciliationResult:
    """本次回收的任务预留、失效执行与重新派发数量。"""

    expired_deliveries: int
    expired_executions: int
    dispatched: int


def reconcile_agent_runs() -> ReconciliationResult:
    """适合在 Worker 运行时补投无主派发，并隔离失去心跳的执行。"""
    expired_executions = 0
    with _dispatch_lock():
        now = timezone.now()
        legacy_deadline = now - timedelta(
            seconds=get_settings().queue_reservation_seconds
        )
        expired_deliveries = (
            AgentRun.objects.filter(status=Status.PENDING)
            .exclude(
                task_id="",
            )
            .filter(
                Q(queue_expires_at__lte=now)
                | Q(queue_expires_at__isnull=True, updated_at__lte=legacy_deadline)
            )
            .update(task_id="", queue_token="", queue_expires_at=None, updated_at=now)
        )
        expired = (
            AgentRun.objects.select_for_update()
            .filter(
                status__in=EXECUTING_STATUSES,
                lease_expires_at__lte=now,
            )
            .order_by("lease_expires_at", "pk")[:100]
        )
        for run in expired:
            expired_executions += transition_run(
                run,
                Status(run.status),
                Status.FAILED,
                error="Worker lease expired. The external outcome may be unknown.",
                finished_at=now,
                run_state="",
                approval_batch=None,
            )
    return ReconciliationResult(
        expired_deliveries, expired_executions, dispatch_pending_runs()
    )


def _release_expired_session(
    run_id: uuid.UUID, *, lease_token: uuid.UUID | None = None
) -> bool:
    """清除失败 Run 的 Session 隔离，可由旧 Worker 按自己的令牌回收。"""
    runs = AgentRun.objects.filter(
        pk=run_id, status=Status.FAILED, lease_token__isnull=False
    )
    if lease_token is not None:
        runs = runs.filter(lease_token=lease_token)
    released = runs.update(
        lease_token=None, lease_expires_at=None, updated_at=timezone.now()
    )
    if released:
        logger.info("Released fenced agent session", extra={"run_id": str(run_id)})
    return bool(released)


def release_expired_agent_run(run_id: uuid.UUID) -> bool:
    """运维确认原 Worker 已退出后，开放该 Session 给其他 Run。"""
    with transaction.atomic():
        released = _release_expired_session(run_id)
        if released:
            transaction.on_commit(dispatch_pending_runs)
    return released


def recover_stuck_runs(mode: str, *, include_pending: bool = False) -> int:
    """保留停机恢复接口，只重投未执行的任务。"""
    if mode not in {"fail", "requeue"}:
        return 0
    updated = 0
    with _dispatch_lock():
        affected = Q(status__in=EXECUTING_STATUSES)
        if include_pending:
            affected |= Q(status=Status.PENDING) & ~Q(task_id="")
        for run in AgentRun.objects.filter(affected).order_by("pk"):
            previous = Status(run.status)
            if mode == "requeue" and previous == Status.PENDING:
                updated += AgentRun.objects.filter(pk=run.pk, status=previous).update(
                    task_id="",
                    queue_token="",
                    queue_expires_at=None,
                    updated_at=timezone.now(),
                )
            else:
                updated += transition_run(
                    run,
                    previous,
                    Status.FAILED,
                    error="Server restart",
                    finished_at=timezone.now(),
                    task_id="",
                    queue_token="",
                    queue_expires_at=None,
                    run_state="",
                    approval_batch=None,
                )
    if mode == "requeue" and updated:
        dispatch_pending_runs()
    return updated
