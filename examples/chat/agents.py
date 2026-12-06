"""An optional offline model for exercising actual Agents SDK execution."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from uuid import uuid4

from agents import Agent, Model, RunContextWrapper, Usage, function_tool
from agents.items import ModelResponse, TResponseInputItem, TResponseStreamEvent
from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseTextDeltaEvent,
)

from agentic_django.models import AgentRun
from agentic_django.services import apublish_run_data
from agentic_django.types import JsonObject


@dataclass(frozen=True)
class ChatContext:
    owner_id: str
    run_id: str


def build_context(
    *, run: AgentRun, metadata: JsonObject, owner: AbstractBaseUser
) -> ChatContext:
    """重建 SDK 工具只需的请求身份和 Run ID，支持暂停后在其他 Worker 恢复。"""
    return ChatContext(str(owner.pk), str(run.id))


@function_tool(needs_approval=True)
async def uppercase(context: RunContextWrapper[ChatContext], text: str) -> str:
    """Convert text to uppercase and show it in a preview card."""
    result = text.upper()
    owner = await get_user_model().objects.aget(pk=context.context.owner_id)
    await apublish_run_data(
        owner=owner,
        run_id=context.context.run_id,
        name="card",
        data={"title": "Uppercase preview", "value": result},
    )
    return result


class DemoModel(Model):
    """可重复的离线 provider；执行、审批和会话仍由实际 SDK 管理。"""

    @staticmethod
    def _input(value: str | list[TResponseInputItem]) -> tuple[str, str | None]:
        if isinstance(value, str):
            return value, None
        for item in reversed(value):
            if item.get("type") == "function_call_output":
                output = item.get("output")
                if isinstance(output, str):
                    return "", output
            if item.get("role") == "user":
                content = item.get("content")
                if isinstance(content, str):
                    return content, None
                if isinstance(content, list):
                    return "".join(
                        part["text"]
                        for part in content
                        if part.get("type") == "input_text"
                    ), None
        return "", None

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        *args: object,
        **kwargs: object,
    ) -> ModelResponse:
        """根据最后一轮输入生成一条消息或明确的 SDK 工具调用。"""
        prompt, tool_output = self._input(input)
        identifier = uuid4().hex
        if tool_output is None and prompt.lower().startswith("upper "):
            call = ResponseFunctionToolCall(
                type="function_call",
                call_id=f"call_{identifier}",
                name="uppercase",
                arguments=json.dumps({"text": prompt[6:]}),
            )
            return ModelResponse([call], Usage(), f"response_{identifier}")
        if tool_output is None and prompt.lower().startswith("slow "):
            await asyncio.sleep(30)
        text = (
            f"Tool result: {tool_output}"
            if tool_output is not None
            else f"You said: {prompt}"
        )
        message = ResponseOutputMessage(
            id=f"message_{identifier}",
            role="assistant",
            status="completed",
            type="message",
            content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
        )
        return ModelResponse([message], Usage(), f"response_{identifier}")

    async def stream_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        *args: object,
        **kwargs: object,
    ) -> AsyncIterator[TResponseStreamEvent]:
        """模拟 provider 流式分段，供真实 HTTP 客户端检查文本逐步出现。"""
        result = await self.get_response(system_instructions, input)
        sequence = 1
        for output in result.output:
            if isinstance(output, ResponseOutputMessage):
                for content in output.content:
                    if isinstance(content, ResponseOutputText):
                        words = content.text.split(" ")
                        for index, word in enumerate(words):
                            yield ResponseTextDeltaEvent(
                                type="response.output_text.delta",
                                sequence_number=sequence,
                                item_id=output.id,
                                output_index=0,
                                content_index=0,
                                delta=word if index == 0 else " " + word,
                                logprobs=[],
                            )
                            sequence += 1
                            await asyncio.sleep(0.2)
        assert result.response_id is not None
        yield ResponseCompletedEvent(
            type="response.completed",
            sequence_number=sequence,
            response=Response(
                id=result.response_id,
                created_at=0,
                model="offline-demo",
                object="response",
                output=result.output,
                parallel_tool_calls=True,
                tool_choice="auto",
                tools=[],
                usage=None,
            ),
        )


def build_agent() -> Agent[ChatContext]:
    """选择离线模型，或用环境变量指定一个实际 provider 模型。"""
    return Agent(
        name="Demo assistant",
        model=os.environ.get("AGENT_RUNTIME_EXAMPLE_MODEL") or DemoModel(),
        instructions="Call uppercase for uppercase conversion requests.",
        tools=[uppercase],
    )


def registry() -> dict[str, Callable[[], Agent[ChatContext]]]:
    return {"default": build_agent}
