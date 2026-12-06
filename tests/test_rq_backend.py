from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(
    importlib.util.find_spec("django_tasks_rq") is None,
    reason="Install the rq extra to test the RQ backend.",
)
def test_rq_configuration_loads_and_submits_the_package_task() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "tests.scenarios.rq_backend"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(
    not os.environ.get("AGENTIC_DJANGO_TEST_REDIS_URL"),
    reason="Set AGENTIC_DJANGO_TEST_REDIS_URL to a dedicated test Redis instance.",
)
def test_real_rq_worker_heartbeats_and_crash_recovery(tmp_path: Path) -> None:
    """启动真实 RQ Worker 子进程并检查租约与工具副作用。"""
    result = subprocess.run(
        [sys.executable, "-m", "tests.scenarios.rq_worker_recovery"],
        env={
            **os.environ,
            "AGENTIC_DJANGO_RQ_TEST_DATABASE": str(tmp_path / "rq.sqlite3"),
            "AGENTIC_DJANGO_RQ_TEST_EFFECTS": str(tmp_path / "effects.txt"),
        },
        capture_output=True,
        text=True,
        timeout=65,
    )
    assert result.returncode == 0, result.stdout + result.stderr
