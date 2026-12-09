"""Host pages for the same runtime session in assistant-ui and HTMX."""

import re
from uuid import UUID

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.views import LoginView
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import include, path
from django.views.decorators.csrf import ensure_csrf_cookie

from agentic_django.models import AgentRun
from agentic_django.registry import get_agent_registry
from agentic_django.views import AgentRunCreateView


SCENARIOS = {
    "tool-ui": (
        "Tool UI",
        "weather Shanghai",
        "Approve the tool to view current conditions from Open-Meteo in WeatherCard. "
        "Refresh to replay its result.",
    ),
    "approval": (
        "Tool approval",
        "upper hello",
        "Approve or deny uppercase, then inspect the tool output and preview.",
    ),
    "workflow": (
        "Handoff and multiple approvals",
        "workflow hello",
        "Allow one tool and deny the other. Refresh during the second approval, "
        "then finish the same Run.",
    ),
    "reconnect": (
        "Stream reconnect",
        "stream",
        "Disconnect the Thread stream during output, then reconnect to the same Run.",
    ),
    "handover": (
        "Switch between clients",
        "upper hello",
        "Start here, approve in HTMX, then return to the Thread.",
    ),
    "memory": (
        "Session history",
        "remember blue",
        "Send the prompt, reload, then send recall. Compare recall in another session.",
    ),
    "sessions": (
        "Session scheduling",
        "upper hello",
        "Leave this Run waiting. Queue a message from HTMX in the same session, "
        "then send a message in the other session.",
    ),
    "cancel": (
        "Cancellation",
        "slow hello",
        "Stop generating, then refresh to see the cancelled Run.",
    ),
    "timeout": (
        "Execution timeout",
        "timeout",
        "Wait for the deadline. Inspect the error and start another turn.",
    ),
    "report": (
        "Structured output",
        "Hello from Django",
        "The report agent returns a validated object that Thread displays as a report.",
    ),
    "generative-ui": (
        "Generative UI",
        "Compare Express ($80, 2 hours) and Economy ($45, 5 hours). "
        "Show a table inside a card titled Shipping comparison.",
        "The model chooses the components. Refresh to replay the generated card.",
    ),
    "access": (
        "Access policy",
        "Request a restricted report",
        "The host denies this Agent before creating or scheduling a Run.",
    ),
}
SCENARIO_AGENTS = {
    "workflow": "workflow",
    "report": "report",
    "generative-ui": "generative-ui",
    "access": "restricted",
}


@login_required
@ensure_csrf_cookie
def chat(request: HttpRequest) -> HttpResponse:
    """以同一会话展示两种 Host UI；认证及数据归属仍由 Django 管理。"""
    # 嵌入示例页面的宿主可以配置自己的 Agent Registry。
    choices = SCENARIOS if "workflow" in get_agent_registry() else {}
    scenario = request.GET.get("scenario", "")
    if scenario not in choices:
        scenario = ""
    key = request.GET.get("thread", scenario or "demo")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key):
        return HttpResponse("Invalid thread", status=400)
    mode = "htmx" if request.GET.get("mode") == "htmx" else "assistant"
    assert isinstance(request.user, AbstractBaseUser)
    runs = list(
        AgentRun.objects.filter(
            owner=request.user,
            session__owner=request.user,
            session__session_key=key,
        ).order_by("-created_at", "-id")[:20]
    )
    return render(
        request,
        "chat/home.html",
        {
            "thread": key,
            "mode": mode,
            "scenarios": choices.items(),
            "scenario": scenario,
            "selected": choices.get(scenario),
            "agent_key": SCENARIO_AGENTS.get(scenario, ""),
            "timeout": getattr(settings, "AGENTIC_DJANGO_EXECUTION_TIMEOUT", None),
            "recent": runs[0] if runs else None,
            "older": reversed(runs[1:]),
        },
    )


class HtmxTurn(AgentRunCreateView):
    def run_response(self, request: HttpRequest, run: AgentRun) -> HttpResponse:
        """为运行挂载新的 HTMX SSE 连接。"""
        return render(request, "chat/turn.html", {"run": run})


@login_required
def inspect_runs(request: HttpRequest, thread: str) -> HttpResponse:
    """展示属主可见的运行列表，通过公共端点查看详情和事件。"""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", thread):
        raise Http404
    assert isinstance(request.user, AbstractBaseUser)
    runs = AgentRun.objects.filter(
        owner=request.user,
        session__owner=request.user,
        session__session_key=thread,
    ).order_by("-created_at", "-id")
    chosen = request.GET.get("run")
    current: AgentRun | None
    if chosen:
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", chosen):
            raise Http404
        try:
            run_id = UUID(chosen)
        except ValueError as exc:
            raise Http404 from exc
        current = get_object_or_404(runs, id=run_id)
    else:
        current = runs.first()
    return render(
        request,
        "chat/runs.html",
        {"thread": thread, "runs": runs[:20], "current": current},
    )


urlpatterns = [
    path("", chat, name="example-chat"),
    path("login/", LoginView.as_view(template_name="chat/login.html"), name="login"),
    path("htmx/turn/", HtmxTurn.as_view(), name="example-turn"),
    path("inspect/<slug:thread>/", inspect_runs, name="example-runs"),
    path("runtime/", include("agentic_django.urls")),
]
