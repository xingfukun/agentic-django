"""Hosted Agents SDK models, tools and handoffs for the Django example."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from typing import Literal

import httpx
from agents import Agent, ModelSettings, OpenAIResponsesModel, RunContextWrapper
from agents import function_tool
from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ImproperlyConfigured
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from agentic_django.conf import get_settings
from agentic_django.models import AgentRun
from agentic_django.services import apublish_run_data
from agentic_django.types import JsonObject


@dataclass(frozen=True)
class ChatContext:
    """示例工具从持久化 Run 重建属主和运行标识。"""

    owner_id: str
    run_id: str


def build_context(
    *, run: AgentRun, metadata: JsonObject, owner: AbstractBaseUser
) -> ChatContext:
    """重建工具调用上下文，支持在不同 Worker 上恢复审批。"""
    return ChatContext(str(owner.pk), str(run.id))


async def hosted_api_key() -> str:
    """在执行模型请求时读取密钥，HTTP 进程可单独恢复 SDK 审批状态。"""
    openai_key = os.environ.get("OPENAI_API_KEY")
    api_key = openai_key or os.environ.get("DASHSCOPE_API_KEY")
    if not api_key:
        raise ImproperlyConfigured(
            "Set OPENAI_API_KEY or DASHSCOPE_API_KEY in the model execution process."
        )
    if not openai_key and not os.environ.get("OPENAI_BASE_URL"):
        raise ImproperlyConfigured("Set OPENAI_BASE_URL for DASHSCOPE_API_KEY.")
    return api_key


@cache
def hosted_model() -> OpenAIResponsesModel:
    """从宿主进程环境创建真实 Responses 客户端。"""
    model = os.environ.get("AGENT_RUNTIME_EXAMPLE_MODEL", "").strip()
    if not model:
        raise ImproperlyConfigured("Set AGENT_RUNTIME_EXAMPLE_MODEL.")
    return OpenAIResponsesModel(
        model=model,
        openai_client=AsyncOpenAI(
            api_key=hosted_api_key,
            base_url=os.environ.get("OPENAI_BASE_URL") or None,
        ),
    )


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


class WeatherLocation(BaseModel):
    """Open-Meteo 地理编码中的位置和坐标。"""

    name: str
    latitude: float
    longitude: float


class WeatherLocations(BaseModel):
    """地理编码响应在找不到城市时可能省略 results。"""

    results: list[WeatherLocation] = []


class CurrentWeather(BaseModel):
    """Open-Meteo 当前天气响应中卡片需要的字段。"""

    temperature_2m: float
    relative_humidity_2m: int
    weather_code: int


class WeatherForecast(BaseModel):
    """Open-Meteo 当前天气响应。"""

    current: CurrentWeather


class WeatherResult(BaseModel):
    """官网 WeatherCard 接收的工具输出。"""

    city: str
    temperatureC: float
    condition: str
    humidity: int


WEATHER_CONDITIONS = {
    0: "Clear",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    **dict.fromkeys((45, 48), "Fog"),
    **dict.fromkeys((51, 53, 55, 56, 57), "Drizzle"),
    **dict.fromkeys((61, 63, 65, 66, 67), "Rain"),
    **dict.fromkeys((71, 73, 75, 77, 85, 86), "Snow"),
    **dict.fromkeys((80, 81, 82), "Rain showers"),
    **dict.fromkeys((95, 96, 99), "Thunderstorm"),
}


@function_tool(name_override="getWeather", needs_approval=True)
async def get_weather(city: str) -> str:
    """Get current weather for a city from Open-Meteo."""
    # 审批完成后才发送城市名称，两个请求都限定在公开天气服务。
    async with httpx.AsyncClient(timeout=10) as client:
        location_response = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "en"},
        )
        location_response.raise_for_status()
        locations = WeatherLocations.model_validate_json(location_response.content)
        if not locations.results:
            return f"No weather location found for {city}."
        location = locations.results[0]
        forecast_response = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": location.latitude,
                "longitude": location.longitude,
                "current": "temperature_2m,relative_humidity_2m,weather_code",
            },
        )
        forecast_response.raise_for_status()
    now = WeatherForecast.model_validate_json(forecast_response.content).current
    return WeatherResult(
        city=location.name,
        temperatureC=now.temperature_2m,
        condition=WEATHER_CONDITIONS.get(now.weather_code, f"Code {now.weather_code}"),
        humidity=now.relative_humidity_2m,
    ).model_dump_json()


@function_tool
async def wait_for_cancellation() -> str:
    """Wait so the caller can exercise cancellation or the execution deadline."""
    await asyncio.sleep((get_settings().execution_timeout or 60) + 5)
    return "Wait finished."


FORMATTER_INSTRUCTIONS = (
    "For 'workflow TEXT', take TEXT from the user's message. In your first turn, "
    "issue two parallel calls to uppercase with 'TEXT first' and 'TEXT second'. "
    "After receiving the results or denials from both calls, call uppercase once "
    "with 'TEXT final'. Do not retry denied calls. After the final result, "
    "briefly report which conversions ran and finish."
)


def build_formatter() -> Agent[ChatContext]:
    """让真实模型发出同批工具调用，再等待下一批审批。"""
    return Agent(
        name="Formatter",
        model=hosted_model(),
        instructions=FORMATTER_INSTRUCTIONS,
        model_settings=ModelSettings(parallel_tool_calls=True),
        tools=[uppercase],
    )


def build_agent() -> Agent[ChatContext]:
    """用真实模型提供日常聊天和工具场景。"""
    return Agent(
        name="Demo assistant",
        model=hosted_model(),
        instructions=(
            "For 'upper TEXT', call uppercase once with TEXT. "
            "For 'weather CITY', call getWeather once with CITY. "
            "For 'workflow TEXT', hand off to Formatter. "
            "For 'slow TEXT' or the exact prompt 'timeout', call "
            "wait_for_cancellation once before answering. "
            "After a tool result or denial, report what happened and don't retry. "
            "For 'remember WORD', acknowledge the word with 'Remembered: WORD'. "
            "For 'recall', answer 'Remembered: WORD' from the latest remember command "
            "in this conversation, or 'Nothing remembered in this session.' if absent. "
            "For 'stream', write a long numbered tutorial with at least 50 steps in "
            "plain text. Do not use tools for remember, recall or stream."
        ),
        tools=[uppercase, get_weather, wait_for_cancellation],
        handoffs=[build_formatter()],
    )


def build_workflow_agent() -> Agent[ChatContext]:
    """单独入口使用 SDK Handoff 作为本轮唯一可用的工具。"""
    return Agent(
        name="Workflow assistant",
        model=hosted_model(),
        instructions="Hand the user's workflow request to Formatter.",
        model_settings=ModelSettings(tool_choice="required"),
        handoffs=[build_formatter()],
    )


class TextReport(BaseModel):
    """由真实模型生成、由 SDK 校验、由 Thread 显示的结构化输出。"""

    text: str
    words: int
    characters: int


def build_report_agent() -> Agent[ChatContext]:
    """通过 Agent Registry 选择结构化输出示例。"""
    return Agent(
        name="Text report",
        model=hosted_model(),
        instructions=(
            "Return a JSON report preserving the exact input text. Count words "
            "separated by whitespace and count characters including spaces."
        ),
        output_type=TextReport,
    )


class UIFact(BaseModel):
    element: Literal["Fact"] = Field(alias="_type")
    label: str
    value: str


class UIText(BaseModel):
    element: Literal["Text"] = Field(alias="_type")
    value: str


class UITableColumn(BaseModel):
    label: str


class UITable(BaseModel):
    element: Literal["Table"] = Field(alias="_type")
    columns: list[UITableColumn]
    rows: list[list[str]]


class UICard(BaseModel):
    element: Literal["Card"] = Field(alias="_type")
    title: str
    children: list[UIFact | UIText | UITable]


@function_tool(output_json_schema=UICard.model_json_schema())
async def present(ui: UICard) -> JsonObject:
    """Present a card composed from facts, text, and tables in the order you choose."""
    return ui.model_dump(mode="json", by_alias=True)


def build_generative_ui_agent() -> Agent[ChatContext]:
    """让模型使用官方组件词汇生成界面，沿用 Django 的工具结果历史。"""
    return Agent(
        name="Generative UI",
        model=hosted_model(),
        instructions=(
            "Use present to compose a Card with Fact, Text, and Table components. "
            "Choose their order and contents based on the user's request. For a "
            "comparison, include a Table and a Fact summarizing the main trade-off. "
            "Use the facts provided by the user and do not invent values."
        ),
        model_settings=ModelSettings(tool_choice="required"),
        tools=[present],
        output_type=UICard,
        tool_use_behavior="stop_on_first_tool",
    )


def allow_demo_run(
    *, owner: AbstractBaseUser, session_key: str, agent_key: str
) -> bool:
    """用专用 Registry key 演示宿主在入队前拒绝访问。"""
    return agent_key != "restricted"


def registry() -> dict[str, Callable[[], Agent[ChatContext]]]:
    """注册所有真实模型场景的入口。"""
    return {
        "default": build_agent,
        "workflow": build_workflow_agent,
        "report": build_report_agent,
        "generative-ui": build_generative_ui_agent,
        "restricted": build_report_agent,
    }
