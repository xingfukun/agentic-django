"""Version static URLs for the locally built example."""

from pathlib import Path

from django import template
from django.templatetags.static import static

register = template.Library()
STATIC_DIR = Path(__file__).resolve().parent / "static"


@register.simple_tag
def example_asset(name: str) -> str:
    """Give rebuilt JavaScript and CSS a new URL for existing browser sessions."""
    url = static(name)
    try:
        modified = (STATIC_DIR / name).stat().st_mtime_ns
    except FileNotFoundError:
        return url
    return f"{url}?v={modified}"
