"""供真实 RQ Worker 子进程运行的测试配置。"""

from __future__ import annotations

import os

from tests import settings as base
from tests.settings import *  # noqa: F403

INSTALLED_APPS = [*base.INSTALLED_APPS, "django_rq", "django_tasks_rq"]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ["AGENTIC_DJANGO_RQ_TEST_DATABASE"],
    },
}
TASKS = {"default": {"BACKEND": "django_tasks_rq.RQBackend", "QUEUES": ["default"]}}
RQ_QUEUES = {"default": {"URL": os.environ["AGENTIC_DJANGO_TEST_REDIS_URL"]}}
AGENTIC_DJANGO_AGENT_REGISTRY = "tests.scenarios.rq_worker_recovery.registry"
AGENTIC_DJANGO_WORKER_LEASE_SECONDS = 3
AGENTIC_DJANGO_CONCURRENCY_LIMIT = 1
