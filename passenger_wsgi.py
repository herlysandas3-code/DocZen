from __future__ import annotations

import asyncio
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


def _load_env_file(path: str) -> None:
    """Load KEY=VALUE lines from an optional .env file in the app root."""
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                if key:
                    os.environ.setdefault(key, value)
    except OSError:
        pass


_load_env_file(os.path.join(BASE_DIR, ".env"))

from a2wsgi import ASGIMiddleware

from app.main import app
from app.services.mystery_automation import automation_loop
from app.services.scheduler import scheduler_loop

_wsgi_app = ASGIMiddleware(app)


class DoczenApplication:
    """Expose the FastAPI app to Passenger and start its background loops."""

    def __init__(self) -> None:
        self._started_loop: asyncio.AbstractEventLoop | None = None

    def _start_background_services(self) -> None:
        loop = _wsgi_app.loop
        if loop is self._started_loop:
            return
        for coroutine_factory in (automation_loop, scheduler_loop):
            asyncio.run_coroutine_threadsafe(coroutine_factory(), loop)
        self._started_loop = loop

    def __call__(self, environ, start_response):
        self._start_background_services()
        return _wsgi_app(environ, start_response)


application = DoczenApplication()
