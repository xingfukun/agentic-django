from __future__ import annotations

from django_tasks import task

from agentic_django.services import execute_run


@task
def run_agent_task(run_id: str, queue_token: str = "") -> None:
    """处理一次派发。升级前的单参数任务仅能领取无令牌的 Run。"""
    execute_run(run_id, queue_token=queue_token)
