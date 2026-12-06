"""使用独立 PostgreSQL 测试数据库验证生产数据库语义。"""

from __future__ import annotations

import os

from tests.settings import *  # noqa: F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("PGHOST", "127.0.0.1"),
        "PORT": os.environ.get("PGPORT", "5432"),
        "NAME": os.environ.get("PGDATABASE", "runtime_test"),
        "USER": os.environ.get("PGUSER", "runtime_test"),
        "PASSWORD": os.environ.get("PGPASSWORD", ""),
    },
}
