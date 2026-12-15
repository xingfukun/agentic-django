"""将有序 Run 事件投影到 AI SDK v7 UI Message Stream。"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from uuid import UUID

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404
from django.views import View

from agentic_django.models import AgentRun
from agentic_django.streaming import _RunStream, stream_response
from agentic_django.types import JsonObject, JsonValue, json_value


def _part(value: JsonObject) -> str:
    """AI SDK 通过 SSE data 帧读取一条 JSON 消息部件。"""
    return f"data: {json.dumps(value)}\n\n"


def _arguments(value: JsonValue) -> JsonValue:
    """SDK 工具参数通常是 JSON 字符串，保留未能解码的参数供宿主显示。"""
    if not isinstance(value, str):
        return value
    try:
        return json_value(json.loads(value))
    except (ValueError, RecursionError):
        return value


class _UIMessage:
    """一个 Run 对应一个助手消息，断线重播使用同一个消息 ID。"""

    def __init__(self, run_id: UUID) -> None:
        self.run_id = str(run_id)
        self.history: list[JsonObject] = []
        self.text: dict[str, str] = {}
        self.open_text: set[str] = set()
        self.text_turn = 0
        self.tools: set[str] = set()
        self.denied: set[str] = set()
        self.approvals: dict[str, list[tuple[int, str]]] = {}
        self.has_final_text = False
        self.status: JsonValue = None

    def opening(self) -> tuple[str, ...]:
        """从头重播当前助手消息，保留上一个 Run 的消息。"""
        return (
            _part({"type": "start", "messageId": self.run_id}),
            _part({"type": "reset-step"}),
        )

    def _emit(self, *chunks: JsonObject) -> Iterator[str]:
        self.history.extend(chunks)
        return map(_part, chunks)

    def _delta(self, part_id: str, text: str) -> Iterator[str]:
        if part_id not in self.open_text:
            self.open_text.add(part_id)
            self.text[part_id] = ""
            yield from self._emit({"type": "text-start", "id": part_id})
        if text:
            self.text[part_id] += text
            yield from self._emit({"type": "text-delta", "id": part_id, "delta": text})

    def _finish_text(self, part_id: str, text: str) -> Iterator[str]:
        """用持久消息修复缓冲缺口，避免在已有文字后重复附加全文。"""
        if part_id not in self.open_text:
            if part_id in self.text:
                return
            yield from self._delta(part_id, text)
        elif text.startswith(self.text[part_id]):
            yield from self._delta(part_id, text[len(self.text[part_id]) :])
        else:
            # 有缺口且后续仍收到部分文本时，重播当前助手消息里的其它部件。
            relevant = [
                index
                for index, part in enumerate(self.history)
                if (
                    part.get("id") == part_id
                    and part["type"] in {"text-start", "text-delta"}
                )
            ]
            position = relevant[0]
            for index in reversed(relevant):
                del self.history[index]
            self.history[position:position] = [
                {"type": "text-start", "id": part_id},
                {"type": "text-delta", "id": part_id, "delta": text},
            ]
            self.text[part_id] = text
            yield _part({"type": "reset-step"})
            yield from map(_part, self.history)
        self.open_text.remove(part_id)
        yield from self._emit({"type": "text-end", "id": part_id})

    def _tool(self, call_id: str, name: str, arguments: JsonValue) -> Iterator[str]:
        if call_id not in self.tools:
            self.tools.add(call_id)
            yield from self._emit(
                {
                    "type": "tool-input-available",
                    "toolCallId": call_id,
                    "toolName": name,
                    "input": _arguments(arguments),
                    "dynamic": True,
                }
            )

    def _status(self, payload: JsonObject) -> Iterator[str]:
        self.status = payload.get("status")
        yield from self._emit(
            {
                "type": "data-agent-run",
                "id": "agent-run",
                "data": {"runId": self.run_id, **payload},
            }
        )
        batch = payload.get("approval_batch")
        if isinstance(batch, dict) and isinstance(batch.get("batch_id"), str):
            batch_id = batch["batch_id"]
            items = batch.get("items")
            assert isinstance(batch_id, str)
            if isinstance(items, list):
                references = self.approvals.setdefault(batch_id, [])
                for item in items:
                    if not isinstance(item, dict) or not isinstance(
                        item.get("index"), int
                    ):
                        continue
                    index = item["index"]
                    assert isinstance(index, int)
                    call_id = item.get("call_id")
                    tool_name = item.get("tool_name")
                    if not isinstance(call_id, str):
                        call_id = f"{batch_id}:{index}"
                    references.append((index, call_id))
                    yield from self._tool(
                        call_id,
                        tool_name if isinstance(tool_name, str) else "tool",
                        item.get("arguments"),
                    )
                    yield from self._emit(
                        {
                            "type": "tool-approval-request",
                            "toolCallId": call_id,
                            "approvalId": f"{batch_id}:{index}",
                        }
                    )
        decision = payload.get("approval_decision")
        if isinstance(decision, dict):
            key = decision.get("batch_id")
            values = decision.get("decisions")
            if isinstance(key, str) and isinstance(values, list):
                for index, call_id in self.approvals.pop(key, []):
                    if not 0 <= index < len(values) or type(values[index]) is not bool:
                        continue
                    approved = values[index] is True
                    yield from self._emit(
                        {
                            "type": "tool-approval-response",
                            "approvalId": f"{key}:{index}",
                            "approved": approved,
                        }
                    )
                    if not approved:
                        self.denied.add(call_id)
                        yield from self._emit(
                            {
                                "type": "tool-output-denied",
                                "toolCallId": call_id,
                            }
                        )

    def _legacy_tool_result(self, result: str, last_model_output: JsonValue) -> bool:
        """Match an already replayed tool to the last recorded provider turn."""
        if self.has_final_text or not isinstance(last_model_output, list):
            return False
        call_ids: set[str] = set()
        for item in last_model_output:
            if not isinstance(item, dict) or item.get("type") == "message":
                return False
            if item.get("type") == "function_call" and isinstance(
                call_id := item.get("call_id"), str
            ):
                call_ids.add(call_id)
        return any(
            part.get("type") == "tool-output-available"
            and part.get("output") == result
            and isinstance(call_id := part.get("toolCallId"), str)
            and call_id in call_ids
            for part in self.history
        )

    def encode(self, sequence: int, event: str, envelope: JsonObject) -> Iterable[str]:
        """语义事件内部格式保持独立，协议字段仅出现在此适配层。"""
        if event == "run_end":
            result = envelope.get("final_output")
            if envelope.get("status") == "completed":
                is_tool = envelope.get("final_output_is_tool")
                if isinstance(result, str) and is_tool is None:
                    is_tool = self._legacy_tool_result(
                        result, envelope.get("last_model_output")
                    )
                if isinstance(result, str) and is_tool is not True:
                    if result and not self.has_final_text:
                        yield from self._finish_text(
                            next(iter(self.open_text), "final"), result
                        )
                elif result is not None:
                    yield from self._emit({"type": "data-final-output", "data": result})
            for part_id in sorted(self.open_text):
                yield from self._finish_text(part_id, self.text[part_id])
            if isinstance(usage := envelope.get("usage"), dict):
                yield from self._emit(
                    {"type": "data-agent-usage", "id": "agent-usage", "data": usage}
                )
            status = envelope.get("status")
            if status != self.status:
                yield from self._status({"status": status})
            if status == "cancelled":
                yield _part({"type": "abort", "reason": "Run cancelled"})
            if status == "failed":
                yield _part({
                    "type": "error",
                    "errorText": (
                        "An error occurred while processing your request. "
                        "Please try again later."
                    ),
                })
            reason = {"cancelled": "interrupted", "failed": "error"}.get(
                str(status), "stop"
            )
            yield _part({"type": "finish", "finishReason": reason})
            yield "data: [DONE]\n\n"
            return
        if event == "run_gap":
            yield from self._emit({"type": "data-run-gap", "data": envelope})
            return
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return
        if event == "run_status_changed":
            yield from self._status(payload)
        elif event == "custom_data":
            name = payload.get("name")
            part_name = (
                name
                if isinstance(name, str) and re.fullmatch(r"[\w-]+", name)
                else "custom"
            )
            yield from self._emit(
                {
                    "type": f"data-{part_name}",
                    "id": str(sequence),
                    "data": payload.get("data"),
                }
            )
        elif event == "agent_updated_stream_event":
            yield from self._emit(
                {"type": "data-agent-update", "id": str(sequence), "data": payload}
            )
        elif event == "text_delta_batch":
            deltas = payload.get("deltas")
            if isinstance(deltas, list):
                for delta in deltas:
                    if (
                        isinstance(delta, dict)
                        and isinstance(text := delta.get("delta"), str)
                        and isinstance(item_id := delta.get("item_id"), str)
                        and type(index := delta.get("content_index")) is int
                    ):
                        yield from self._delta(
                            f"{self.text_turn}:{item_id}:{index}", text
                        )
        else:
            item = payload.get("item")
            if isinstance(item, dict) and isinstance(raw := item.get("raw_item"), dict):
                yield from self._item(sequence, item, raw)

    def _item(self, sequence: int, item: JsonObject, raw: JsonObject) -> Iterator[str]:
        kind = raw.get("type")
        call_id = raw.get("call_id")
        if kind == "function_call" and item.get("type") == "tool_call_item":
            name = raw.get("name")
            if isinstance(call_id, str) and isinstance(name, str):
                yield from self._tool(call_id, name, raw.get("arguments"))
        elif kind == "function_call_output" and isinstance(call_id, str):
            if call_id in self.tools and call_id not in self.denied:
                yield from self._emit(
                    {
                        "type": "tool-output-available",
                        "toolCallId": call_id,
                        "output": raw.get("output"),
                    }
                )
        elif kind == "message" and raw.get("role") == "assistant":
            content = raw.get("content")
            if isinstance(content, list):
                for index, value in enumerate(content):
                    if isinstance(value, dict):
                        text = (
                            value.get("text")
                            if value.get("type") == "output_text"
                            else value.get("refusal")
                        )
                        if isinstance(text, str):
                            self.has_final_text = True
                            yield from self._finish_text(
                                f"{self.text_turn}:"
                                f"{raw.get('id') or sequence}:{index}",
                                text,
                            )
            self.text_turn += 1


def ui_stream_response(
    request: HttpRequest,
    owner: AbstractBaseUser,
    run_id: UUID,
) -> StreamingHttpResponse:
    """新连接总从本次助手消息的起点重播。"""
    message = _UIMessage(run_id)
    stream = _RunStream(
        owner,
        run_id,
        0,
        encode=message.encode,
        opening=message.opening(),
        include_final_output=True,
    )
    return stream_response(
        request,
        stream,
        extra_headers={
            "x-vercel-ai-ui-message-stream": "v1",
            "X-Agent-Run-ID": str(run_id),
        },
    )


class AgentRunUIStreamView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, run_id: UUID) -> HttpResponseBase:
        """认证且按会话属主过滤，允许刷新后读取同一个助手消息。"""
        owner = request.user
        if not isinstance(owner, AbstractBaseUser):
            return HttpResponse(status=403)
        get_object_or_404(
            AgentRun, pk=run_id, owner_id=owner.pk, session__owner_id=owner.pk
        )
        return ui_stream_response(request, owner, run_id)
