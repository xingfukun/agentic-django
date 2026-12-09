from __future__ import annotations

from uuid import uuid4

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from agentic_django.models import AgentRun
from agentic_django.services import publish_run_data


@pytest.mark.django_db(transaction=True)
def test_runtime_migration_preserves_existing_data_and_stops_pauses_on_downgrade(
    user: User,
) -> None:
    """先写入上游结构，再验证迁移及旧 Worker 不会重放已排队审批。"""
    before = [("agentic_django", "0003_agentrequestlimit")]
    after = MigrationExecutor(connection).loader.graph.leaf_nodes("agentic_django")
    try:
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        session = apps.get_model("agentic_django", "AgentSession").objects.create(
            session_key="existing",
            owner_id=user.id,
        )
        old_run = apps.get_model("agentic_django", "AgentRun").objects.create(
            session_id=session.pk,
            owner_id=user.id,
            status="pending",
            input_payload="old",
        )
        MigrationExecutor(connection).migrate(after)
        current = AgentRun.objects.get(pk=old_run.pk)
        assert current.status == "pending" and current.run_state == ""
        assert current.input_payload == "old" and current.approval_batch is None
        assert current.usage is None
        assert current.final_output_is_tool is None

        AgentRun.objects.filter(pk=current.pk).update(
            run_state="checkpoint",
            approval_batch=uuid4(),
            task_id="test-task",
        )
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        restored = apps.get_model("agentic_django", "AgentRun").objects.get(
            pk=current.pk
        )
        assert restored.status == "failed" and restored.task_id == ""
        assert restored.input_payload == "old" and restored.finished_at is not None
    finally:
        MigrationExecutor(connection).migrate(after)


@pytest.mark.django_db(transaction=True)
def test_downgrade_clears_tagged_deliveries_and_retains_pending_runs(
    user: User,
) -> None:
    """降级后让旧版本能为保存的 Pending Run 重新派发。"""
    from agentic_django.models import AgentSession

    before = [("agentic_django", "0004_runtime_lifecycle")]
    after = MigrationExecutor(connection).loader.graph.leaf_nodes("agentic_django")
    session = AgentSession.objects.create(session_key="delivery", owner=user)
    run = AgentRun.objects.create(
        owner=user,
        session=session,
        input_payload="persist this",
        queue_token=str(uuid4()),
        task_id="tagged-rq-job",
    )
    try:
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        old_run = apps.get_model("agentic_django", "AgentRun").objects.get(pk=run.pk)
        assert old_run.status == "pending" and old_run.task_id == ""
        assert old_run.input_payload == "persist this"
    finally:
        MigrationExecutor(connection).migrate(after)


@pytest.mark.django_db(transaction=True)
def test_migration_backfills_the_cursor_from_the_latest_retained_event(
    user: User,
) -> None:
    """旧记录即使从非零序号开始，升级和清理后也不复用游标。"""
    before = [("agentic_django", "0005_worker_delivery_leases")]
    after = MigrationExecutor(connection).loader.graph.leaf_nodes("agentic_django")
    try:
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        session = apps.get_model("agentic_django", "AgentSession").objects.create(
            session_key="cursor-migration",
            owner_id=user.id,
        )
        old_run = apps.get_model("agentic_django", "AgentRun").objects.create(
            session_id=session.pk,
            owner_id=user.id,
            input_payload="input",
        )
        apps.get_model("agentic_django", "AgentEvent").objects.create(
            run_id=old_run.pk,
            event_type="tool_called",
            sequence=7,
            payload={},
        )
        MigrationExecutor(connection).migrate(after)
        current = AgentRun.objects.get(pk=old_run.pk)
        assert current.last_event_sequence == 7
        current.events.all().delete()
        event = publish_run_data(owner=user, run_id=current.pk, name="after", data={})
        assert event.sequence == 8
    finally:
        MigrationExecutor(connection).migrate(after)
