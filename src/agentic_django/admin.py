from __future__ import annotations

from typing import TYPE_CHECKING

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import ForeignKey, OneToOneField, QuerySet
from django.http import HttpRequest
from django.utils import timezone

from .lifecycle import SESSION_HOLDER, Status, transition_run
from .models import AgentEvent, AgentRun, AgentSession, AgentSessionItem
from .services import enqueue_agent_run

# Django admin classes are generic only in the stubs.
if TYPE_CHECKING:
    SessionItemInlineBase = admin.TabularInline[AgentSessionItem, AgentSession]
    EventInlineBase = admin.TabularInline[AgentEvent, AgentRun]
    SessionAdminBase = admin.ModelAdmin[AgentSession]
    RunAdminBase = admin.ModelAdmin[AgentRun]
    EventAdminBase = admin.ModelAdmin[AgentEvent]
else:
    SessionItemInlineBase = admin.TabularInline
    EventInlineBase = admin.TabularInline
    SessionAdminBase = admin.ModelAdmin
    RunAdminBase = admin.ModelAdmin
    EventAdminBase = admin.ModelAdmin


def _owner_search_fields() -> list[str]:
    user_model = get_user_model()
    field_names = {field.name for field in user_model._meta.fields}
    lookups = []
    for name in dict.fromkeys(
        [
            user_model.USERNAME_FIELD,
            user_model.get_email_field_name(),
        ]
    ):
        if name not in field_names:
            continue
        field = user_model._meta.get_field(name)
        lookup = f"owner__{name}"
        while isinstance(field, (ForeignKey, OneToOneField)):
            field = field.target_field
            lookup += f"__{field.name}"
        lookups.append(lookup)
    return lookups


class AgentSessionItemInline(SessionItemInlineBase):
    model = AgentSessionItem
    extra = 0
    readonly_fields = ("sequence", "payload", "created_at")


class AgentEventInline(EventInlineBase):
    model = AgentEvent
    extra = 0
    readonly_fields = ("sequence", "event_type", "payload", "created_at")
    ordering = ("sequence",)

    def get_queryset(self, request: HttpRequest) -> QuerySet[AgentEvent]:
        return super().get_queryset(request).filter(expires_at__isnull=True)


@admin.register(AgentSession)
class AgentSessionAdmin(SessionAdminBase):
    list_display = ("session_key", "owner", "created_at", "updated_at")
    search_fields = ("session_key",)
    inlines = [AgentSessionItemInline]

    def get_search_fields(self, request: HttpRequest) -> list[str]:
        return [*self.search_fields, *_owner_search_fields()]

    def get_readonly_fields(
        self,
        request: HttpRequest,
        obj: AgentSession | None = None,
    ) -> list[str]:
        if obj is not None:
            return ["owner", "session_key"]
        return []


@admin.register(AgentRun)
class AgentRunAdmin(RunAdminBase):
    list_display = ("id", "agent_key", "owner", "status", "created_at")
    list_filter = ("status", "agent_key")
    search_fields = ("id", "agent_key")
    readonly_fields = ("created_at", "updated_at", "started_at", "finished_at")
    exclude = ("run_state", "approval_batch", "queue_token", "lease_token")
    inlines = [AgentEventInline]
    actions = ["requeue_runs", "purge_runs"]

    def get_search_fields(self, request: HttpRequest) -> list[str]:
        return [*self.search_fields, *_owner_search_fields()]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: AgentRun | None = None,
    ) -> bool:
        return obj is None and super().has_change_permission(request, obj)

    def get_readonly_fields(
        self,
        request: HttpRequest,
        obj: AgentRun | None = None,
    ) -> list[str]:
        if obj is not None:
            return [
                field.name
                for field in self.model._meta.concrete_fields
                if field.name not in self.exclude
            ]
        return list(self.readonly_fields)

    @admin.action(permissions=["change"], description="Requeue selected runs")
    def requeue_runs(self, request: HttpRequest, queryset: QuerySet[AgentRun]) -> None:
        # 运营人员显式发起重排。保留活跃执行和待审批的 Session 预留。
        updated = 0
        with transaction.atomic():
            for run in queryset.exclude(SESSION_HOLDER).order_by("pk"):
                previous = Status(run.status)
                if previous == Status.PENDING:
                    changed = AgentRun.objects.filter(
                        pk=run.pk,
                        status=previous,
                        approval_batch__isnull=True,
                    ).update(
                        task_id="",
                        queue_token="",
                        queue_expires_at=None,
                        updated_at=timezone.now(),
                    )
                else:
                    changed = transition_run(
                        run,
                        previous,
                        Status.PENDING,
                        error="",
                        final_output=None,
                        final_output_is_tool=None,
                        raw_responses=None,
                        usage=None,
                        last_response_id="",
                        started_at=None,
                        finished_at=None,
                        task_id="",
                    )
                if changed:
                    updated += 1
                    enqueue_agent_run(str(run.pk))
        skipped = queryset.filter(SESSION_HOLDER).count()
        self.message_user(
            request,
            f"Requeued {updated} runs. Skipped {skipped} active runs.",
        )

    @admin.action(permissions=["delete"], description="Purge selected runs")
    def purge_runs(self, request: HttpRequest, queryset: QuerySet[AgentRun]) -> None:
        total = queryset.count()
        queryset.delete()
        self.message_user(request, f"Purged {total} runs.")


@admin.register(AgentEvent)
class AgentEventAdmin(EventAdminBase):
    list_display = ("run", "event_type", "sequence", "created_at")
    list_filter = ("event_type",)
    search_fields = ("run__id",)

    def get_queryset(self, request: HttpRequest) -> QuerySet[AgentEvent]:
        return super().get_queryset(request).filter(expires_at__isnull=True)
