"""Run 状态写入及其持久化通知。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TypedDict, Unpack
from uuid import UUID

from django.db import transaction
from django.db.models import F, Max, Q
from django.utils import timezone

from agentic_django.models import AgentEvent, AgentRun
from agentic_django.signals import agent_run_event, agent_run_status_changed
from agentic_django.types import JsonObject, JsonValue

Status = AgentRun.Status
EXECUTING_STATUSES = (Status.RUNNING, Status.CANCELLING)
TERMINAL_STATUSES = (Status.COMPLETED, Status.FAILED, Status.CANCELLED)
SESSION_HOLDER = (
    Q(status__in=(*EXECUTING_STATUSES, Status.WAITING_APPROVAL))
    | Q(status=Status.PENDING, approval_batch__isnull=False)
    | Q(status=Status.FAILED, lease_token__isnull=False)
)
_TRANSITIONS: dict[Status, set[Status]] = {
    Status.PENDING: {Status.RUNNING, Status.CANCELLED, Status.FAILED},
    Status.RUNNING: {
        Status.WAITING_APPROVAL,
        Status.CANCELLING,
        Status.COMPLETED,
        Status.FAILED,
    },
    Status.WAITING_APPROVAL: {Status.PENDING, Status.CANCELLED},
    Status.CANCELLING: {Status.CANCELLED, Status.FAILED},
    Status.CANCELLED: {Status.PENDING},
    Status.COMPLETED: {Status.PENDING},
    Status.FAILED: {Status.PENDING},
}
logger = logging.getLogger(__name__)


class TransitionFields(TypedDict, total=False):
    """与状态一起写入的生命周期字段。"""

    approval_batch: UUID | None
    error: str
    final_output: JsonValue
    final_output_is_tool: bool | None
    finished_at: datetime | None
    last_response_id: str
    raw_responses: JsonValue
    usage: JsonObject | None
    run_state: str
    started_at: datetime | None
    task_id: str
    queue_token: str
    queue_expires_at: datetime | None
    lease_token: UUID | None
    lease_expires_at: datetime | None


def transition_run(
    run: AgentRun,
    previous: Status,
    status: Status,
    *,
    event_data: JsonObject | None = None,
    **fields: Unpack[TransitionFields],
) -> bool:
    """仅当状态、审批批次与执行所有权仍匹配时写入。"""
    if status not in _TRANSITIONS[previous]:
        raise ValueError(f"Invalid run transition: {previous} -> {status}")
    with transaction.atomic():
        changed = AgentRun.objects.filter(
            pk=run.pk,
            status=previous,
            approval_batch=run.approval_batch,
            queue_token=run.queue_token,
            lease_token=run.lease_token,
        ).update(status=status, updated_at=timezone.now(), **fields)
        if not changed:
            return False
        run.refresh_from_db()
        record_status(run, previous, event_data=event_data)
    return True


def record_status(
    run: AgentRun,
    previous: Status | None,
    *,
    event_data: JsonObject | None = None,
) -> None:
    """在调用者写入 Run 的事务中追加事件，提交后再发送通知。"""
    status = run.status
    event = AgentEvent.objects.create(
        run=run,
        sequence=allocate_event_sequence(run),
        event_type="run_status_changed",
        payload={**(event_data or {}), "previous_status": previous, "status": status},
    )

    def notify() -> None:
        logger.info(
            "Agent run status changed",
            extra={
                "run_id": str(run.pk),
                "previous_status": previous,
                "status": status,
            },
        )
        agent_run_status_changed.send_robust(
            sender=AgentRun,
            run_id=run.pk,
            previous_status=previous,
            status=status,
        )
        notify_event(run, event)

    transaction.on_commit(notify, robust=True)


def allocate_event_sequence(run: AgentRun, *, minimum: int = 1) -> int:
    """在写锁事务中分配游标。回收旧事件也不会复用已分配的值。"""
    runs = AgentRun.objects.filter(pk=run.pk)
    cursor = runs.values_list("last_event_sequence", flat=True).get()
    last_sequence = run.events.aggregate(last=Max("sequence"))["last"]
    if last_sequence is not None and not isinstance(last_sequence, int):
        raise TypeError("Event sequence must be an integer")
    sequence = max(cursor + 1, (last_sequence or 0) + 1, minimum)
    runs.update(last_event_sequence=sequence)
    run.last_event_sequence = sequence
    return sequence


def store_worker_event(run: AgentRun, event: AgentEvent) -> bool:
    """Store a streamed event under the same Run write lock as status changes."""
    with transaction.atomic():
        runs = AgentRun.objects.filter(pk=run.pk)
        if run.lease_token is not None:
            runs = runs.filter(
                lease_token=run.lease_token, status__in=EXECUTING_STATUSES
            )
        if not runs.update(id=F("id")):
            return False
        event.sequence = allocate_event_sequence(run, minimum=event.sequence)
        event.save()
    return True


def notify_event(run: AgentRun, event: AgentEvent) -> None:
    """保留既有事件 Signal 的参数和异常边界。"""
    agent_run_event.send_robust(
        sender=AgentEvent,
        run=run,
        event=event,
        sequence=event.sequence,
        event_type=event.event_type,
        payload=event.payload,
    )
