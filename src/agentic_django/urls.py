from __future__ import annotations

from django.urls import path

from agentic_django import views
from agentic_django.ai_sdk import AgentRunUIStreamView
from agentic_django.streaming import AgentRunStreamView

app_name = "agents"

urlpatterns = [
    path("runs/", views.AgentRunCreateView.as_view(), name="run-create"),
    path(
        "runs/ui-stream/",
        views.AgentRunUIStreamCreateView.as_view(),
        name="run-ui-create",
    ),
    path("runs/<uuid:run_id>/", views.AgentRunDetailView.as_view(), name="run-detail"),
    path(
        "runs/<uuid:run_id>/fragment/",
        views.AgentRunFragmentView.as_view(),
        name="run-fragment",
    ),
    path(
        "runs/<uuid:run_id>/events/",
        views.AgentRunEventsView.as_view(),
        name="run-events",
    ),
    path("runs/<uuid:run_id>/stream/", AgentRunStreamView.as_view(), name="run-stream"),
    path(
        "runs/<uuid:run_id>/ui-stream/",
        AgentRunUIStreamView.as_view(),
        name="run-ui-stream",
    ),
    path(
        "runs/<uuid:run_id>/approvals/",
        views.AgentRunApprovalView.as_view(),
        name="run-approvals",
    ),
    path(
        "runs/<uuid:run_id>/cancel/",
        views.AgentRunCancelView.as_view(),
        name="run-cancel",
    ),
    path(
        "sessions/<slug:session_key>/runs/",
        views.AgentSessionRunsView.as_view(),
        name="session-runs",
    ),
    path(
        "sessions/<slug:session_key>/items/",
        views.AgentSessionItemsView.as_view(),
        name="session-items",
    ),
]
