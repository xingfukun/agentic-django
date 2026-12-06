from __future__ import annotations

import asyncio
import logging
import traceback
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from threading import local
from typing import TYPE_CHECKING, Protocol, TypeVar

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser

from agents import Agent, RunContextWrapper, RunState, Runner
from agents.items import TResponseInputItem
from agents.memory.session import Session
from agents.result import RunResult, RunResultStreaming
from agents.stream_events import RunItemStreamEvent, StreamEvent
from asgiref.sync import sync_to_async
from django.conf import settings as django_settings
from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone
from django.utils.module_loading import import_string

from agentic_django.async_bridge import run_async
from agentic_django.conf import get_concurrency_limit, get_settings
from agentic_django.lifecycle import (
    EXECUTING_STATUSES,
    SESSION_HOLDER,
    Status,
    TransitionFields,
    next_event_sequence,
    notify_event,
    record_status,
    transition_run,
)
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


class RunStateConflict(ValueError):
    """Run 已改变，调用方需要读取最新的状态或审批批次。"""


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


def enqueue_agent_run(run_id: str) -> None:
    def _enqueue() -> None:
        token = f"queued:{uuid.uuid4()}"
        reserved = AgentRun.objects.filter(
            id=run_id, status=AgentRun.Status.PENDING, task_id=""
        ).update(task_id=token, updated_at=timezone.now())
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
                task_result = run_agent_task.enqueue(run_id)
            except Exception:
                # Release only reservations that this callback still owns.
                pending.appendleft((run_id, token))
                for pending_id, pending_token in pending:
                    AgentRun.objects.filter(
                        id=pending_id,
                        task_id=pending_token,
                    ).update(task_id="", updated_at=timezone.now())
                raise
            AgentRun.objects.filter(id=run_id, task_id=token).update(
                task_id=task_result.id, updated_at=timezone.now()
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
        while len(enqueued) < available:
            # Fetch one eligible row per slot without loading the full backlog.
            run = pending_runs.exclude(session_id__in=active_sessions).first()
            if run is None:
                break
            active_sessions.add(run.session_id)
            token = f"queued:{uuid.uuid4()}"
            run.task_id = token
            run.save(update_fields=["task_id", "updated_at"])
            enqueued.append((str(run.id), token))

        if not enqueued:
            return 0

        transaction.on_commit(lambda: _enqueue_reserved_runs(enqueued))
        return len(enqueued)


def execute_run(run_id: str) -> None:
    run = AgentRun.objects.select_related("session", "owner").get(id=run_id)
    if run.status != AgentRun.Status.PENDING:
        return
    if not _reserve_run_slot(run):
        AgentRun.objects.filter(id=run_id, status=AgentRun.Status.PENDING).update(
            task_id="", updated_at=timezone.now()
        )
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
                return await Runner.run(
                    agent,
                    await _runner_input(run, agent, context),
                    session=session,
                    context=context,
                    **run_options,
                )

            result = run_async(_monitor_execution, run, _run)
        if result.interruptions:
            if not isinstance(result, (RunResult, RunResultStreaming)):
                raise ValueError("Tool approval requires an SDK result with RunState")
            if not transition_run(
                run,
                Status.RUNNING,
                Status.WAITING_APPROVAL,
                run_state=result.to_state().to_string(),
                approval_batch=uuid.uuid4(),
                task_id="",
            ):
                _finish_cancelled(run)
        else:
            fields: TransitionFields = {
                "final_output": json_value(serializer.serialize(result.final_output)),
                "raw_responses": json_value(serializer.serialize(result.raw_responses)),
                "last_response_id": result.last_response_id or "",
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
            _dispatch_after_run(run)


def _finish_execution(run: AgentRun, status: Status, fields: TransitionFields) -> bool:
    """提交执行结果。并发取消已先提交时，保留取消结果。"""
    fields["finished_at"] = timezone.now()
    fields["task_id"] = ""
    fields["run_state"] = ""
    fields["approval_batch"] = None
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
    return ApprovalBatch(
        run.approval_batch,
        tuple(
            PendingApproval(
                index,
                item.call_id,
                item.agent.name,
                item.qualified_name,
                item.arguments,
            )
            for index, item in enumerate(state.get_interruptions())
        ),
    )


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
        raise ValueError("Supply one boolean decision for each approval in the batch")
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
    cancelling = AgentRun.objects.filter(pk=run.pk, status=Status.CANCELLING)
    if await cancelling.aexists():
        raise _RunCancelled()
    worker = asyncio.create_task(execution())
    deadline = asyncio.timeout(get_settings().execution_timeout)
    returned = False
    try:
        async with deadline:
            while True:
                done, _ = await asyncio.wait({worker}, timeout=0.25)
                if done:
                    result = worker.result()
                    returned = True
                    return result
                if await cancelling.aexists():
                    raise _RunCancelled()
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


def _reserve_run_slot(run: AgentRun) -> bool:
    limit = get_concurrency_limit()
    with _dispatch_lock():
        running_count = AgentRun.objects.filter(status__in=EXECUTING_STATUSES).count()
        if running_count >= limit:
            return False
        if (
            AgentRun.objects.filter(SESSION_HOLDER, session_id=run.session_id)
            .exclude(
                pk=run.pk,
            )
            .exists()
        ):
            return False
        run.refresh_from_db(fields=["status", "approval_batch", "started_at"])
        return transition_run(
            run,
            Status.PENDING,
            Status.RUNNING,
            started_at=run.started_at or timezone.now(),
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
    return options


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
    return await RunState.from_string(
        agent,
        run.run_state,
        context_override=RunContextWrapper(context=context),
    )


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
    starting_sequence = next_event_sequence(run)
    stream: RunResultStreaming | None = None

    async def _consume() -> RunResultStreaming:
        nonlocal stream
        result = Runner.run_streamed(
            agent,
            await _runner_input(run, agent, context),
            session=session,
            context=context,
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
    try:
        async for event in events:
            payload = _serialize_event(event_serializer, event)
            if payload is None:
                continue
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
            result.release_agents()
        raise


def _persist_event(run: AgentRun, event: AgentEvent) -> None:
    """取得与状态转换相同的写锁，再分配事件序号。"""
    with transaction.atomic():
        AgentRun.objects.filter(pk=run.pk).update(id=F("id"))
        event.sequence = max(event.sequence, next_event_sequence(run))
        event.save()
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


def recover_stuck_runs(mode: str, *, include_pending: bool = False) -> int:
    """停机维护时恢复队列预留或结束不确定的执行；保留人工重放旧接口。"""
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
                    updated_at=timezone.now(),
                )
            elif mode == "requeue" and previous == Status.RUNNING and not run.run_state:
                updated += transition_run(
                    run,
                    previous,
                    Status.PENDING,
                    error="",
                    started_at=None,
                    finished_at=None,
                    task_id="",
                )
            else:
                updated += transition_run(
                    run,
                    previous,
                    Status.FAILED,
                    error="Server restart",
                    finished_at=timezone.now(),
                    task_id="",
                    run_state="",
                    approval_batch=None,
                )
    if mode == "requeue" and updated:
        dispatch_pending_runs()
    return updated
