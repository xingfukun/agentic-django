from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from agentic_django.types import JsonObject, JsonValue

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class AgentSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session_key = models.CharField(max_length=255)
    owner: models.ForeignKey[AbstractBaseUser, AbstractBaseUser] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="agent_sessions",
    )
    metadata: models.JSONField[JsonObject, JsonObject] = models.JSONField(
        default=dict, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("owner", "session_key")
        indexes = [
            models.Index(
                fields=["owner", "session_key"],
                name="agent_sess_owner_key_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.session_key} ({self.owner_id})"

    def clean(self) -> None:
        super().clean()
        if self.pk and self.runs.exclude(owner_id=self.owner_id).exists():
            raise ValidationError(
                {
                    "owner": "The session owner must match the owners of its runs.",
                }
            )


class AgentSessionItem(models.Model):
    session = models.ForeignKey(
        AgentSession,
        on_delete=models.CASCADE,
        related_name="items",
    )
    sequence = models.PositiveBigIntegerField()
    payload: models.JSONField[JsonValue, JsonValue] = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("session", "sequence")
        ordering = ["sequence"]
        indexes = [
            models.Index(
                fields=["session", "sequence"],
                name="agent_sess_item_seq_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.session_id}:{self.sequence}"


class AgentRun(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        WAITING_APPROVAL = "waiting_approval", "Waiting approval"
        CANCELLING = "cancelling", "Cancelling"
        CANCELLED = "cancelled", "Cancelled"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        AgentSession,
        on_delete=models.CASCADE,
        related_name="runs",
    )
    owner: models.ForeignKey[AbstractBaseUser, AbstractBaseUser] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="agent_runs",
    )
    agent_key = models.CharField(max_length=200)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    input_payload: models.JSONField[JsonValue, JsonValue] = models.JSONField()
    final_output: models.JSONField[JsonValue, JsonValue] = models.JSONField(
        null=True, blank=True
    )
    raw_responses: models.JSONField[JsonValue, JsonValue] = models.JSONField(
        null=True, blank=True
    )
    usage: models.JSONField[JsonObject | None, JsonObject | None] = models.JSONField(
        null=True, blank=True, editable=False
    )
    last_response_id = models.CharField(max_length=200, blank=True, default="")
    error = models.TextField(blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    metadata: models.JSONField[JsonObject, JsonObject] = models.JSONField(
        default=dict, blank=True
    )
    task_id = models.CharField(max_length=200, blank=True, default="")
    queue_token = models.CharField(
        max_length=36, blank=True, default="", editable=False
    )
    queue_expires_at = models.DateTimeField(null=True, editable=False)
    lease_token = models.UUIDField(null=True, editable=False)
    lease_expires_at = models.DateTimeField(null=True, editable=False)
    run_state = models.TextField(blank=True, default="", editable=False)
    approval_batch = models.UUIDField(null=True, editable=False)
    last_event_sequence = models.PositiveBigIntegerField(default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["session"],
                condition=models.Q(
                    status__in=("running", "waiting_approval", "cancelling")
                )
                | models.Q(status="pending", approval_batch__isnull=False)
                | models.Q(status="failed", lease_token__isnull=False),
                name="agent_run_one_active_session",
            ),
        ]
        indexes = [
            models.Index(
                fields=["owner", "status"],
                name="agent_run_owner_status_idx",
            ),
            models.Index(
                fields=["status", "created_at"],
                name="agent_run_status_created_idx",
            ),
            models.Index(
                fields=["status", "queue_expires_at"], name="agent_run_queue_due_idx"
            ),
            models.Index(
                fields=["status", "lease_expires_at"], name="agent_run_lease_due_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.agent_key}:{self.status}"

    def clean(self) -> None:
        super().clean()
        if self.session_id is not None and self.owner_id is not None:
            session_owner = (
                AgentSession.objects.using(self._state.db)
                .filter(pk=self.session_id)
                .values_list("owner_id", flat=True)
                .first()
            )
            if session_owner is not None and session_owner != self.owner_id:
                raise ValidationError(
                    {
                        "session": "The session must belong to the run owner.",
                    }
                )


class AgentEvent(models.Model):
    run = models.ForeignKey(
        AgentRun,
        on_delete=models.CASCADE,
        related_name="events",
    )
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=64)
    payload: models.JSONField[JsonValue, JsonValue] = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("run", "sequence")
        ordering = ["sequence"]

    def __str__(self) -> str:
        return f"{self.run_id}:{self.sequence}"


class AgentTextBatch(models.Model):
    """短期文本批次与 Run 公用游标，内容可放在可选共享缓存。"""

    run = models.ForeignKey(
        AgentRun, on_delete=models.CASCADE, related_name="text_batches"
    )
    sequence = models.PositiveBigIntegerField()
    payload: models.JSONField[JsonObject | None, JsonObject | None] = models.JSONField(
        null=True,
        default=None,
    )
    cache_key = models.CharField(max_length=80, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "sequence"], name="agent_text_batch_sequence"
            ),
        ]


class AgentRunLock(models.Model):
    key = models.CharField(max_length=40, primary_key=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.key


class AgentRequestLimit(models.Model):
    owner: models.OneToOneField[AbstractBaseUser, AbstractBaseUser] = (
        models.OneToOneField(
            settings.AUTH_USER_MODEL,
            on_delete=models.CASCADE,
            related_name="agent_request_limit",
        )
    )
    window_started_at = models.DateTimeField(default=timezone.now)
    count = models.PositiveBigIntegerField(default=0)
