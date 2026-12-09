from __future__ import annotations

from argparse import ArgumentParser
from datetime import timedelta
from typing import Literal, TypeVar

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Exists, F, Model, OuterRef, Q, QuerySet
from django.utils import timezone

from agentic_django.conf import get_settings, normalize_cleanup_policy
from agentic_django.lifecycle import SESSION_HOLDER, TERMINAL_STATUSES
from agentic_django.models import AgentEvent, AgentRun, AgentSession
from agentic_django.types import CleanupPolicy

M = TypeVar("M", bound=Model)

DEFAULT_BATCH_SIZE = 500
DEFAULT_RUN_STATUSES: list[str] = list(TERMINAL_STATUSES)


class Command(BaseCommand):
    help = "Prune old Agentic Django data (runs, events, sessions)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--events-days", type=int)
        parser.add_argument("--runs-days", type=int)
        parser.add_argument("--sessions-days", type=int)
        parser.add_argument("--runs-statuses", type=str)
        parser.add_argument("--batch-size", type=int)
        parser.add_argument("--dry-run", action="store_true", default=False)
        group = parser.add_mutually_exclusive_group()
        group.add_argument(
            "--sessions-require-empty",
            action="store_true",
            dest="sessions_require_empty",
        )
        group.add_argument(
            "--sessions-allow-nonempty",
            action="store_false",
            dest="sessions_require_empty",
        )
        parser.set_defaults(sessions_require_empty=None)

    def handle(self, *args: object, **options: object) -> None:
        policy = normalize_cleanup_policy(get_settings().cleanup_policy)
        policy = self._apply_overrides(policy, options)

        batch_size = policy.get("batch_size", DEFAULT_BATCH_SIZE)
        if batch_size < 1:
            raise CommandError("batch_size must be >= 1")

        dry_run = bool(options.get("dry_run"))
        prefix = "Would delete" if dry_run else "Deleted"

        now = timezone.now()

        expired_batches = self._delete_queryset(
            AgentEvent.objects.filter(expires_at__lte=now),
            batch_size,
            dry_run,
        )
        if expired_batches:
            self.stdout.write(f"{prefix} {expired_batches} expired text batches.")

        if not any(
            key in policy for key in ("events_days", "runs_days", "sessions_days")
        ):
            if not expired_batches:
                self.stdout.write("No cleanup policy configured; nothing to do.")
            return

        if "events_days" in policy:
            cutoff = now - timedelta(days=policy["events_days"])
            count = self._delete_queryset(
                AgentEvent.objects.filter(
                    expires_at__isnull=True, created_at__lt=cutoff
                ),
                batch_size,
                dry_run,
            )
            self.stdout.write(f"{prefix} {count} events.")

        if "runs_days" in policy:
            cutoff = now - timedelta(days=policy["runs_days"])
            statuses = policy.get("runs_statuses", DEFAULT_RUN_STATUSES)
            count = self._delete_queryset(
                AgentRun.objects.filter(
                    status__in=statuses, updated_at__lt=cutoff
                ).exclude(SESSION_HOLDER),
                batch_size,
                dry_run,
            )
            self.stdout.write(f"{prefix} {count} runs.")

        if "sessions_days" in policy:
            cutoff = now - timedelta(days=policy["sessions_days"])
            sessions = AgentSession.objects.filter(updated_at__lt=cutoff).filter(
                ~Exists(
                    AgentRun.objects.filter(session_id=OuterRef("pk")).filter(
                        SESSION_HOLDER | Q(status=AgentRun.Status.PENDING)
                    )
                )
            )
            require_empty = policy.get("sessions_require_empty", True)
            if require_empty:
                sessions = sessions.filter(
                    runs__isnull=True, items__isnull=True
                ).distinct()
            count = self._delete_queryset(sessions, batch_size, dry_run)
            self.stdout.write(f"{prefix} {count} sessions.")

    def _apply_overrides(
        self,
        policy: CleanupPolicy,
        options: dict[str, object],
    ) -> CleanupPolicy:
        updated = policy.copy()

        keys: tuple[
            Literal["events_days", "runs_days", "sessions_days", "batch_size"], ...
        ] = (
            "events_days",
            "runs_days",
            "sessions_days",
            "batch_size",
        )
        for key in keys:
            value = options.get(key)
            if value is None:
                continue
            if type(value) is not int or value < 1:
                raise CommandError(f"{key} must be an integer >= 1")
            updated[key] = value

        statuses = options.get("runs_statuses")
        if statuses is not None:
            if not isinstance(statuses, str):
                raise CommandError("runs_statuses must be a string")
            updated["runs_statuses"] = self._parse_statuses(statuses)

        require_empty = options.get("sessions_require_empty")
        if require_empty is not None:
            if not isinstance(require_empty, bool):
                raise CommandError("sessions_require_empty must be a boolean")
            updated["sessions_require_empty"] = require_empty

        return updated

    def _parse_statuses(self, value: str) -> list[str]:
        statuses = [status.strip() for status in value.split(",") if status.strip()]
        if not statuses:
            raise CommandError("runs-statuses cannot be empty")
        valid = {choice for choice, _ in AgentRun.Status.choices}
        invalid = sorted(set(statuses) - valid)
        if invalid:
            raise CommandError(f"Invalid run status values: {', '.join(invalid)}")
        return statuses

    def _delete_queryset(
        self,
        queryset: QuerySet[M],
        batch_size: int,
        dry_run: bool,
    ) -> int:
        if dry_run:
            return queryset.count()
        total = 0
        base = queryset.order_by("pk")
        last_pk = None
        while True:
            candidates = base if last_pk is None else base.filter(pk__gt=last_pk)
            ids = list(candidates.values_list("pk", flat=True)[:batch_size])
            if not ids:
                break
            last_pk = ids[-1]
            with transaction.atomic(using=queryset.db):
                rows = base.model._default_manager.using(queryset.db).filter(pk__in=ids)
                # Write first so SQLite also locks before eligibility is read.
                primary_key = base.model._meta.pk
                assert primary_key is not None
                rows.update(**{primary_key.name: F("pk")})
                list(
                    rows.select_for_update().order_by("pk").values_list("pk", flat=True)
                )
                if base.model is AgentSession:
                    # Keep requeue from changing terminal runs during deletion.
                    list(
                        AgentRun.objects.using(queryset.db)
                        .filter(session_id__in=ids)
                        .order_by("pk")
                        .select_for_update()
                        .values_list("pk", flat=True)
                    )
                eligible_ids = list(
                    base.filter(pk__in=ids).values_list("pk", flat=True)
                )
                _, counts = rows.filter(pk__in=eligible_ids).delete()
                total += counts.get(base.model._meta.label, 0)
        return total
