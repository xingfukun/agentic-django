"""ASGI entry point for running the example and serving static files in development."""

import os

from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "examples.chat.settings")
application = ASGIStaticFilesHandler(get_asgi_application())
