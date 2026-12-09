from __future__ import annotations

import json
import re
from datetime import datetime
from uuid import UUID

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.views import View
from django_htmx.http import HttpResponseStopPolling, trigger_client_event

from agentic_django.async_bridge import run_async
from agentic_django.conf import get_settings, parse_rate_limit
from agentic_django.lifecycle import TERMINAL_STATUSES
from agentic_django.models import AgentRun, AgentSession
from agentic_django.rate_limits import admit_request
from agentic_django.registry import get_agent_registry
from agentic_django.services import (
    InvalidApprovalDecisions,
    RunStateConflict,
    cancel_agent_run,
    get_run_approvals,
    resolve_run_approvals,
    submit_agent_run,
)
from agentic_django.sessions import get_session
from agentic_django.types import (
    JsonObject,
    JsonValue,
    json_value,
    run_input,
    run_options,
)

RUN_UPDATE_TRIGGER = "run-update"
MAX_QUERY_LIMIT = 2**63 - 1
MAX_JSON_DEPTH = 100
TERMINAL_RUN_STATUSES = frozenset(TERMINAL_STATUSES)


class AgentRunCreateView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponseBase:
        limit_error = _enforce_request_limits(request)
        if limit_error is not None:
            return limit_error
        try:
            payload = _parse_payload(request)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        session_key = payload.get("session_key")
        if not session_key:
            return JsonResponse({"error": "session_key is required"}, status=400)
        if (
            not isinstance(session_key, str)
            or len(session_key) > 255
            or re.fullmatch(r"[-a-zA-Z0-9_]+", session_key) is None
        ):
            return JsonResponse(
                {"error": "session_key must be 1-255 ASCII letters, digits, _ or -"},
                status=400,
            )

        input_payload = payload.get("input")
        if input_payload in (None, ""):
            return JsonResponse({"error": "input is required"}, status=400)
        if not isinstance(input_payload, (str, list)):
            return JsonResponse({"error": "input must be a string or list"}, status=400)
        input_limit_error = _enforce_input_limits(input_payload)
        if input_limit_error is not None:
            return input_limit_error

        settings_config = get_settings()
        agent_key = payload.get("agent_key")
        if agent_key is None or agent_key == "":
            agent_key = settings_config.default_agent_key
        if not isinstance(agent_key, str):
            return JsonResponse({"error": "agent_key must be a string"}, status=400)
        registry = get_agent_registry()
        if agent_key not in registry:
            return JsonResponse({"error": "Unknown agent_key"}, status=400)

        metadata: JsonObject = {}
        config_payload = payload.get("config")
        if config_payload is not None:
            if not isinstance(config_payload, dict):
                return JsonResponse({"error": "config must be an object"}, status=400)
            if config_payload and not settings_config.allow_http_run_options:
                return JsonResponse(
                    {"error": "Client run options are disabled"}, status=400
                )
            metadata["run_options"] = config_payload
        context_payload = payload.get("context")
        if context_payload is not None:
            metadata["context"] = context_payload

        try:
            validated_input = run_input(input_payload)
            run_options(metadata.get("run_options", {}))
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)

        try:
            run = submit_agent_run(
                owner=_authenticated_owner(request),
                session_key=session_key,
                agent_key=agent_key,
                input_payload=validated_input,
                metadata=metadata,
            )
        except PermissionDenied:
            return JsonResponse({"error": "Access to this agent is denied"}, status=403)

        return self.run_response(request, run)

    def run_response(self, request: HttpRequest, run: AgentRun) -> HttpResponseBase:
        """让外部协议复用 Run 创建和校验，只替换成功响应。"""
        if _is_htmx(request):
            return _render_run_fragment_response(request, run)
        return JsonResponse({"run_id": str(run.id), "status": run.status})


class AgentRunUIStreamCreateView(AgentRunCreateView):
    def run_response(self, request: HttpRequest, run: AgentRun) -> HttpResponseBase:
        """把新建 Run 接到 AI SDK 的流，继续使用原数据库记录。"""
        from agentic_django.ai_sdk import ui_stream_response

        return ui_stream_response(request, _authenticated_owner(request), run.id)


class AgentRunDetailView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, run_id: UUID) -> JsonResponse:
        run = get_object_or_404(AgentRun, id=run_id, owner=request.user)
        payload: JsonObject = {
            "run_id": str(run.id),
            "status": run.status,
            "final_output": run.final_output,
            "error": run.error,
            "started_at": _format_time(run.started_at),
            "finished_at": _format_time(run.finished_at),
        }
        if run.usage is not None:
            payload["usage"] = run.usage
        return JsonResponse(payload)


class AgentRunFragmentView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, run_id: UUID) -> HttpResponse:
        run = get_object_or_404(AgentRun, id=run_id, owner=request.user)
        return _render_run_fragment_response(request, run)


class AgentRunApprovalView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, run_id: UUID) -> HttpResponse:
        """读取当前审批批次，避免将 SDK 快照放入 HTTP 响应。"""
        try:
            batch = get_run_approvals(
                owner=_authenticated_owner(request), run_id=run_id
            )
        except AgentRun.DoesNotExist as exc:
            raise Http404 from exc
        except RunStateConflict:
            return JsonResponse({"error": "No current approval batch"}, status=409)
        return JsonResponse({"run_id": str(run_id), **batch.public_data()})

    def post(self, request: HttpRequest, run_id: UUID) -> HttpResponse:
        """提交当前批次的全部决定，CSRF 检查由 Django 中间件执行。"""
        try:
            if request.content_type == "application/json":
                payload = _parse_payload(request)
                value = payload.get("decisions")
                if not isinstance(value, list) or not all(
                    type(item) is bool for item in value
                ):
                    raise ValueError("decisions must be an array of booleans")
                decisions = {index: item is True for index, item in enumerate(value)}
                batch_id = payload.get("batch_id")
            else:
                batch_id = request.POST.get("batch_id")
                decisions = {}
                for key, item in request.POST.items():
                    if key.startswith("decision-"):
                        if not re.fullmatch(
                            r"decision-[0-9]{1,10}", key
                        ) or item not in {"yes", "no"}:
                            raise ValueError("Invalid approval form decision")
                        decisions[int(key.removeprefix("decision-"))] = item == "yes"
            if not isinstance(batch_id, str):
                raise ValueError("batch_id must be a UUID")
            parsed_id = UUID(batch_id)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        try:
            run = resolve_run_approvals(
                owner=_authenticated_owner(request),
                run_id=run_id,
                batch_id=parsed_id,
                decisions=decisions,
            )
        except AgentRun.DoesNotExist as exc:
            raise Http404 from exc
        except RunStateConflict:
            return JsonResponse({"error": "The approval batch has changed"}, status=409)
        except InvalidApprovalDecisions:
            return JsonResponse(
                {"error": "Supply one decision per tool call"}, status=400
            )
        if _is_htmx(request):
            return _render_run_fragment_response(request, run)
        return JsonResponse({"run_id": str(run.id), "status": run.status})


class AgentRunCancelView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest, run_id: UUID) -> HttpResponse:
        """显式取消 Run，关闭任意 SSE 连接都不会触发该调用。"""
        try:
            run = cancel_agent_run(owner=_authenticated_owner(request), run_id=run_id)
        except AgentRun.DoesNotExist as exc:
            raise Http404 from exc
        if _is_htmx(request):
            return _render_run_fragment_response(request, run)
        return JsonResponse({"run_id": str(run.id), "status": run.status})


class AgentSessionRunsView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, session_key: str) -> HttpResponse:
        """恢复会话的最近 Run，客户端可用协议回放补齐消息内容。"""
        session = get_object_or_404(
            AgentSession, session_key=session_key, owner=request.user
        )
        try:
            limit = _parse_limit(request)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        if limit is not None and limit > 100:
            return JsonResponse({"error": "limit must be at most 100"}, status=400)
        runs = list(
            session.runs.filter(owner_id=_authenticated_owner(request).pk).order_by(
                "-created_at",
                "-id",
            )[: 50 if limit is None else limit]
        )
        return JsonResponse(
            {
                "runs": [
                    {
                        "run_id": str(run.id),
                        "status": run.status,
                        "input": run.input_payload,
                    }
                    for run in reversed(runs)
                ]
            }
        )


class AgentRunEventsView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, run_id: UUID) -> JsonResponse:
        if not get_settings().enable_events:
            return JsonResponse({"error": "events disabled"}, status=404)

        run = get_object_or_404(AgentRun, id=run_id, owner=request.user)
        after_param = request.GET.get("after")
        try:
            after = int(after_param) if after_param else None
        except ValueError:
            return JsonResponse({"error": "after must be an integer"}, status=400)
        try:
            limit = _parse_limit(request)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)

        events = run.events.filter(expires_at__isnull=True).order_by("sequence")
        if after is not None:
            events = events.filter(sequence__gt=after)
        if limit is not None:
            events = events[:limit]

        payload = [
            {
                "sequence": event.sequence,
                "event_type": event.event_type,
                "payload": event.payload,
                "created_at": _format_time(event.created_at),
            }
            for event in events
        ]
        return JsonResponse({"run_id": str(run.id), "events": payload})


class AgentSessionItemsView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, session_key: str) -> HttpResponse:
        session = get_object_or_404(
            AgentSession,
            session_key=session_key,
            owner=request.user,
        )
        try:
            limit = _parse_limit(request)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        backend_session = get_session(
            session.session_key, _authenticated_owner(request)
        )
        items = [
            {key: value for key, value in item.items() if key != "provider_data"}
            for item in run_async(backend_session.get_items, limit)
        ]
        if _is_htmx(request):
            html_items = [{"payload": item} for item in items]
            return render(
                request,
                "agentic_django/partials/conversation.html",
                {"session": session, "items": html_items},
            )
        return JsonResponse({"session_key": session_key, "items": items})


def _parse_limit(request: HttpRequest) -> int | None:
    value = request.GET.get("limit")
    if not value:
        return None
    try:
        limit = int(value)
    except ValueError as exc:
        raise ValueError("limit must be a non-negative integer") from exc
    if limit < 0:
        raise ValueError("limit must be a non-negative integer")
    if limit > MAX_QUERY_LIMIT:
        raise ValueError("limit exceeds the supported integer range")
    return limit


def _parse_payload(request: HttpRequest) -> JsonObject:
    if request.content_type and "application/json" in request.content_type:
        if not request.body:
            return {}
        try:
            payload = _load_json(request.body)
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid JSON payload") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON payload must be an object")
        return payload
    payload = {key: json_value(value) for key, value in request.POST.items()}
    for field in ("config", "context"):
        if field in payload:
            payload[field] = _parse_json_value(payload[field])
    return payload


def _parse_json_value(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        try:
            return _load_json(value)
        except json.JSONDecodeError:
            return value
    return value


def _load_json(value: str | bytes) -> JsonValue:
    try:
        return json_value(json.loads(value), max_depth=MAX_JSON_DEPTH)
    except RecursionError as exc:
        raise ValueError("JSON payload is nested too deeply") from exc


def _authenticated_owner(request: HttpRequest) -> AbstractBaseUser:
    owner = request.user
    if not isinstance(owner, AbstractBaseUser):
        raise ValueError("An authenticated user is required")
    return owner


def _is_htmx(request: HttpRequest) -> bool:
    return bool(getattr(request, "htmx", False))


def _render_run_fragment_response(request: HttpRequest, run: AgentRun) -> HttpResponse:
    template_name = "agentic_django/partials/run_fragment.html"
    context: dict[str, object] = {"run": run}
    if run.status == AgentRun.Status.WAITING_APPROVAL:
        try:
            context["approval_batch"] = get_run_approvals(
                owner=_authenticated_owner(request),
                run_id=run.id,
            )
        except RunStateConflict:
            run.refresh_from_db()
        except AgentRun.DoesNotExist as exc:
            raise Http404 from exc
    response: HttpResponse
    if _is_htmx(request) and run.status in TERMINAL_RUN_STATUSES:
        response = HttpResponseStopPolling(
            render_to_string(template_name, context, request=request)
        )
    else:
        response = render(request, template_name, context)
    return _with_run_update_trigger(response)


def _with_run_update_trigger(response: HttpResponse) -> HttpResponse:
    return trigger_client_event(response, RUN_UPDATE_TRIGGER)


def _format_time(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _enforce_request_limits(request: HttpRequest) -> JsonResponse | None:
    settings_config = get_settings()
    max_bytes = settings_config.max_input_bytes
    if max_bytes is not None:
        if request.content_type == "multipart/form-data":
            try:
                body_size = int(request.META.get("CONTENT_LENGTH") or 0)
            except (TypeError, ValueError):
                body_size = 0
        else:
            body_size = len(request.body)
        if body_size > max_bytes:
            return JsonResponse({"error": "payload too large"}, status=413)
    rate_limit = parse_rate_limit(settings_config.rate_limit)
    if rate_limit is None:
        return None
    max_calls, period_seconds = rate_limit
    user_id = getattr(request.user, "pk", None)
    if user_id is None:
        return None
    if not admit_request(_authenticated_owner(request), max_calls, period_seconds):
        return JsonResponse({"error": "rate limit exceeded"}, status=429)
    return None


def _enforce_input_limits(input_payload: JsonValue) -> JsonResponse | None:
    settings_config = get_settings()
    max_items = settings_config.max_input_items
    if max_items is None:
        return None
    if isinstance(input_payload, list) and len(input_payload) > max_items:
        return JsonResponse({"error": "too many input items"}, status=413)
    return None
