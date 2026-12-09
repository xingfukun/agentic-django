"""Local Django project demonstrating the runtime with or without Redis."""

import os
from pathlib import Path

from agents import RunConfig

BASE_DIR = Path(__file__).resolve().parent
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "agent-runtime-local-example")
DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

ROOT_URLCONF = "examples.chat.urls"
ASGI_APPLICATION = "examples.chat.asgi.application"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "django_htmx",
    "agentic_django",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get(
            "AGENT_RUNTIME_EXAMPLE_DB", str(BASE_DIR / "db.sqlite3")
        ),
        "OPTIONS": {"timeout": 20},
    }
}
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "libraries": {"example_assets": "examples.chat.assets"},
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
            ],
        },
    }
]
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
USE_TZ = True
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
AGENTIC_DJANGO_AGENT_REGISTRY = "examples.chat.agents.registry"
AGENTIC_DJANGO_CONTEXT_FACTORY = "examples.chat.agents.build_context"
AGENTIC_DJANGO_ENABLE_EVENTS = True
AGENTIC_DJANGO_DEFAULT_RUN_OPTIONS = {"run_config": RunConfig(tracing_disabled=True)}
AGENTIC_DJANGO_ALLOW_HTTP_RUN_OPTIONS = False
AGENTIC_DJANGO_ACCESS_POLICY = "examples.chat.agents.allow_demo_run"
AGENTIC_DJANGO_EXECUTION_TIMEOUT = int(
    os.environ.get("AGENT_RUNTIME_EXAMPLE_TIMEOUT", "60")
)

if redis_url := os.environ.get("AGENT_RUNTIME_EXAMPLE_REDIS_URL"):
    INSTALLED_APPS += ["django_rq", "django_tasks_rq"]
    RQ_QUEUES = {"default": {"URL": redis_url}}
    TASKS = {"default": {"BACKEND": "django_tasks_rq.RQBackend", "QUEUES": ["default"]}}
else:
    TASKS = {"default": {"BACKEND": "django_tasks.backends.immediate.ImmediateBackend"}}
