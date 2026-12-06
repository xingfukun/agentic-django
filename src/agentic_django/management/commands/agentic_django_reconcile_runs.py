from __future__ import annotations

from argparse import ArgumentParser
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from agentic_django.services import reconcile_agent_runs, release_expired_agent_run


class Command(BaseCommand):
    help = "Recover stale task deliveries and fail expired worker leases."

    def add_arguments(self, parser: ArgumentParser) -> None:
        """提供常规在线回收及人工解除单个会话隔离的入口。"""
        parser.add_argument(
            "--release-run",
            type=UUID,
            help="Release a failed run's session after its original worker has exited.",
        )

    def handle(self, *args: object, **options: object) -> None:
        """报告本轮回收结果，调度错误由调用方或运行计划重试。"""
        run_id = options.get("release_run")
        if isinstance(run_id, UUID):
            if not release_expired_agent_run(run_id):
                raise CommandError("This run has no fenced session to release.")
            self.stdout.write(f"Released the session for {run_id}.")
            return
        result = reconcile_agent_runs()
        self.stdout.write(
            f"Expired deliveries: {result.expired_deliveries}; "
            f"expired executions: {result.expired_executions}; "
            f"dispatched: {result.dispatched}."
        )
