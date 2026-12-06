"""Install both distribution formats into independent virtual environments."""

from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
import venv
from pathlib import Path

SMOKE_TEST = """
from importlib.metadata import distribution

import django
from django.conf import settings

def registry():
    return {}

settings.configure(
    SECRET_KEY="distribution-smoke-test",
    INSTALLED_APPS=[
        "django.contrib.auth", "django.contrib.contenttypes", "agentic_django",
    ],
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
    AGENTIC_DJANGO_AGENT_REGISTRY="__main__.registry",
)
django.setup()

from django.core.management import call_command
from django.db import connection
from agentic_django import urls

call_command("migrate", interactive=False, verbosity=0)
with connection.cursor() as cursor:
    columns = connection.introspection.get_table_description(
        cursor, "agentic_django_agentrun",
    )
    assert {"run_state", "usage"} <= {column.name for column in columns}

installed = distribution("django-agent-runtime")
assert any(path.name == "LICENSE" for path in installed.files or ())
assert urls.urlpatterns
print(f"Verified {installed.metadata['Name']} {installed.version}")
"""


def verify(archive: Path) -> None:
    with tempfile.TemporaryDirectory(
        prefix="django-agent-runtime-install-"
    ) as directory:
        root = Path(directory)
        environment = venv.EnvBuilder(with_pip=True)
        environment.create(root)
        python = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        process_env = os.environ.copy()
        process_env.pop("PYTHONPATH", None)
        subprocess.run(
            [python, "-m", "pip", "install", str(archive)],
            cwd=root,
            env=process_env,
            check=True,
        )
        subprocess.run(
            [python, "-m", "pip", "check"], cwd=root, env=process_env, check=True
        )
        subprocess.run(
            [python, "-c", SMOKE_TEST], cwd=root, env=process_env, check=True
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=Path, help="Directory containing PDM build outputs"
    )
    directory: Path = parser.parse_args().directory.resolve()
    wheels = list(directory.glob("*.whl"))
    sdists = list(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        parser.error(
            "Provide a directory containing one wheel and one source distribution"
        )
    for archive in [*wheels, *sdists]:
        verify(archive)


if __name__ == "__main__":
    main()
