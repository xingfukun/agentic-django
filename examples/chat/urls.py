"""Host pages for the same runtime session in assistant-ui and HTMX."""

import re

from django.contrib.auth.decorators import login_required
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.views import LoginView
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import include, path
from django.views.decorators.csrf import ensure_csrf_cookie

from agentic_django.models import AgentRun
from agentic_django.views import AgentRunCreateView


@login_required
@ensure_csrf_cookie
def chat(request: HttpRequest) -> HttpResponse:
    """以同一会话展示两种 Host UI；认证及数据归属仍由 Django 管理。"""
    key = request.GET.get("thread", "demo")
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
            "recent": runs[0] if runs else None,
            "older": reversed(runs[1:]),
        },
    )


class HtmxTurn(AgentRunCreateView):
    def run_response(self, request: HttpRequest, run: AgentRun) -> HttpResponse:
        """为运行挂载新的 HTMX SSE 连接。"""
        return render(request, "chat/turn.html", {"run": run})


urlpatterns = [
    path("", chat, name="example-chat"),
    path("login/", LoginView.as_view(template_name="chat/login.html"), name="login"),
    path("htmx/turn/", HtmxTurn.as_view(), name="example-turn"),
    path("runtime/", include("agentic_django.urls")),
]
