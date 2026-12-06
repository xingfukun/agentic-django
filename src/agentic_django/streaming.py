"""按 Run 游标发送持久化事件，适用于 ASGI 与 WSGI。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Iterator
from uuid import UUID

from asgiref.sync import sync_to_async
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.handlers.asgi import ASGIRequest
from django.http import HttpRequest, HttpResponse, JsonResponse, StreamingHttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views import View

from agentic_django.lifecycle import TERMINAL_STATUSES
from agentic_django.live_events import read_text_batch
from agentic_django.models import AgentEvent, AgentRun, AgentTextBatch
from agentic_django.types import JsonObject, JsonValue

_PAGE_SIZE = 100
_POLL_SECONDS = 0.25
_HEARTBEAT_SECONDS = 15.0
_MAX_SEQUENCE = 2**63 - 1


def _frame(sequence: int, kind: str, payload: JsonObject) -> str:
    """对事件类型与数据分别编码，用户数据不能插入 SSE 字段。"""
    event_type = kind if re.fullmatch(r"[a-zA-Z0-9_.-]+", kind) else "run_event"
    return f"id: {sequence}\nevent: {event_type}\ndata: {json.dumps(payload)}\n\n"


class _RunStream:
    """为同一次 HTTP 连接保存游标，不和其它进程共享内存。"""

    def __init__(self, owner: AbstractBaseUser, run_id: UUID, after: int) -> None:
        self.owner = owner
        self.run_id = run_id
        self.after = after
        self.heartbeat_at = time.monotonic() + _HEARTBEAT_SECONDS

    def poll(self) -> tuple[list[str], bool]:
        """读取所有权、已提交游标和一页范围内的事件。"""
        run = (
            AgentRun.objects.filter(
                pk=self.run_id,
                owner_id=self.owner.pk,
                session__owner_id=self.owner.pk,
            )
            .only("status", "last_event_sequence")
            .first()
        )
        if run is None:
            return [], True

        frames: list[str] = []
        items: list[AgentEvent | AgentTextBatch] = list(
            run.events.filter(
                sequence__gt=self.after,
                sequence__lte=run.last_event_sequence,
            ).order_by("sequence")[:_PAGE_SIZE]
        )
        items.extend(
            run.text_batches.filter(
                sequence__gt=self.after,
                sequence__lte=run.last_event_sequence,
                expires_at__gt=timezone.now(),
            ).order_by("sequence")[:_PAGE_SIZE]
        )
        events = sorted(items, key=lambda event: event.sequence)[:_PAGE_SIZE]
        for event in events:
            payload: JsonValue
            if isinstance(event, AgentTextBatch):
                payload = read_text_batch(event)
                if payload is None:
                    self._gap(frames, event.sequence)
                    continue
                event_type = "text_delta_batch"
            else:
                payload = event.payload
                event_type = event.event_type
            self._gap(frames, event.sequence - 1)
            self.after = event.sequence
            frames.append(
                _frame(
                    event.sequence,
                    event_type,
                    {
                        "sequence": event.sequence,
                        "event_type": event_type,
                        "payload": payload,
                        "created_at": event.created_at.isoformat(),
                    },
                )
            )

        if len(events) < _PAGE_SIZE:
            self._gap(frames, run.last_event_sequence)
        finished = (
            run.status in TERMINAL_STATUSES and self.after >= run.last_event_sequence
        )
        if finished:
            frames.append(_frame(self.after, "run_end", {"status": run.status}))
        if not frames and time.monotonic() >= self.heartbeat_at:
            frames.append(": heartbeat\n\n")
        if frames:
            self.heartbeat_at = time.monotonic() + _HEARTBEAT_SECONDS
        return frames, finished

    def _gap(self, frames: list[str], last_missing: int) -> None:
        """推进已过期游标，告诉客户端哪些范围不能补读。"""
        if last_missing > self.after:
            frames.append(
                _frame(
                    last_missing,
                    "run_gap",
                    {
                        "from_sequence": self.after + 1,
                        "through_sequence": last_missing,
                    },
                )
            )
            self.after = last_missing

    def __iter__(self) -> Iterator[str]:
        """WSGI 迭代由请求线程读取数据库与等待。"""
        yield ": connected\n\n"
        while True:
            frames, stop = self.poll()
            yield from frames
            if stop:
                return
            if not frames:
                time.sleep(_POLL_SECONDS)

    async def __aiter__(self) -> AsyncIterator[str]:
        """ASGI 等待时释放线程，ORM 查询通过 Django 的同步边界。"""
        yield ": connected\n\n"
        poll = sync_to_async(self.poll, thread_sensitive=True)
        while True:
            frames, stop = await poll()
            for frame in frames:
                yield frame
            if stop:
                return
            if not frames:
                await asyncio.sleep(_POLL_SECONDS)


class AgentRunStreamView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, run_id: UUID) -> HttpResponseBase:
        """读取指定 Run 的 SSE，使用浏览器的 Last-Event-ID 恢复游标。"""
        owner = request.user
        if not isinstance(owner, AbstractBaseUser):
            return HttpResponse(status=403)
        run = get_object_or_404(
            AgentRun,
            pk=run_id,
            owner_id=owner.pk,
            session__owner_id=owner.pk,
        )
        raw = request.headers.get("Last-Event-ID") or request.GET.get("after")
        if raw is not None and (
            not re.fullmatch(r"[0-9]{1,19}", raw) or int(raw) > _MAX_SEQUENCE
        ):
            return JsonResponse({"error": "Invalid event cursor"}, status=400)
        after = int(raw) if raw is not None else 0
        if (
            raw is not None
            and run.status in TERMINAL_STATUSES
            and after >= run.last_event_sequence
        ):
            return HttpResponse(
                status=204, headers={"Cache-Control": "private, no-store"}
            )

        stream = _RunStream(owner, run_id, after)
        content = aiter(stream) if isinstance(request, ASGIRequest) else iter(stream)
        return StreamingHttpResponse(
            content,
            content_type="text/event-stream",
            headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"},
        )
