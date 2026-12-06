"""把文本增量聚成短期批次，与持久化语义事件使用同一顺序。"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from uuid import uuid4

from asgiref.sync import sync_to_async
from django.core.cache import caches
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from openai.types.responses import ResponseTextDeltaEvent

from agentic_django.conf import get_settings
from agentic_django.lifecycle import EXECUTING_STATUSES, allocate_event_sequence
from agentic_django.models import AgentRun, AgentTextBatch
from agentic_django.types import JsonObject, JsonValue, json_value

logger = logging.getLogger(__name__)
_FLUSH_SECONDS = 0.15
_BATCH_SIZE = 64


def _publish(run: AgentRun, entries: list[JsonValue]) -> None:
    """先写可选缓存，再用 Run 写锁发布可重放的批次收据。"""
    settings = get_settings()
    expires_at = timezone.now() + timedelta(seconds=settings.text_buffer_seconds)
    payload: JsonObject | None = {"deltas": entries}
    cache_key = ""
    if settings.stream_cache_alias is not None:
        cache_key = f"agentic-django:text:{uuid4().hex}"
        try:
            caches[settings.stream_cache_alias].set(
                cache_key,
                payload,
                timeout=settings.text_buffer_seconds,
            )
        except Exception:
            # 收据仍会提交，让断线客户端能识别正文已经丢失。
            logger.exception(
                "Failed to cache text batch", extra={"run_id": str(run.pk)}
            )
        payload = None
    with transaction.atomic():
        held = AgentRun.objects.filter(
            pk=run.pk,
            lease_token=run.lease_token,
            status__in=EXECUTING_STATUSES,
        ).update(id=F("id"))
        if held:
            AgentTextBatch.objects.create(
                run=run,
                sequence=allocate_event_sequence(run),
                payload=payload,
                cache_key=cache_key,
                expires_at=expires_at,
            )


def read_text_batch(batch: AgentTextBatch) -> JsonObject | None:
    """读取仍可用的批次。正文缺失时由 SSE 显式报告游标缺口。"""
    if batch.payload is not None:
        return batch.payload
    alias = get_settings().stream_cache_alias
    if alias is None or not batch.cache_key:
        return None
    try:
        stored: object = caches[alias].get(batch.cache_key)
        if not isinstance(stored, dict):
            return None
        payload = json_value(stored)
    except Exception:
        logger.exception(
            "Failed to read text batch", extra={"run_id": str(batch.run_id)}
        )
        return None
    return payload if isinstance(payload, dict) else None


class TextDeltaBuffer:
    """同一运行切片只启动一个合批任务，语义事件前等待批次提交。"""

    def __init__(self, run: AgentRun) -> None:
        self.run = run
        self.entries: list[JsonValue] = []
        self.ready = asyncio.Event()
        self.publisher: asyncio.Task[None] | None = None

    async def add(self, event: ResponseTextDeltaEvent) -> None:
        """保留 SDK 的输出位置，让前端能把增量路由到正确的消息部件。"""
        self.entries.append(
            {
                "delta": event.delta,
                "item_id": event.item_id,
                "output_index": event.output_index,
                "content_index": event.content_index,
            }
        )
        if self.publisher is None or self.publisher.done():
            self.publisher = asyncio.create_task(self._drain())
        if len(self.entries) >= _BATCH_SIZE:
            await self.flush()

    async def flush(self) -> None:
        """冲刷已缓冲内容；等待者取消时允许发出中的数据库写入完成。"""
        if self.publisher is not None and not self.publisher.done():
            self.ready.set()
            await asyncio.shield(self.publisher)

    async def _drain(self) -> None:
        """按间隔发布，或在语义事件及切片结束前即时提交。"""
        while self.entries:
            try:
                await asyncio.wait_for(self.ready.wait(), timeout=_FLUSH_SECONDS)
            except TimeoutError:
                pass
            self.ready.clear()
            entries, self.entries = self.entries, []
            try:
                await sync_to_async(_publish, thread_sensitive=True)(self.run, entries)
            except Exception:
                logger.exception(
                    "Failed to publish text batch", extra={"run_id": str(self.run.pk)}
                )
        self.ready.clear()
