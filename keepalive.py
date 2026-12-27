"""Ping the Doczen status endpoint to keep the Passenger app process alive.

Run from a cPanel cron job every minute. The app process stays warm, so the
automation loop can finish long video runs after the browser is closed.
"""
from __future__ import annotations

import base64
import pathlib
import urllib.request

BASE_DIR = pathlib.Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
URL = "https://doczen.softobit.com/api/automation/status"


def _read_password() -> str:
    try:
        for raw_line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            if key.strip() == "DOCZEN_PASSWORD":
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                return value
    except OSError:
        pass
    return ""


def main() -> None:
    request = urllib.request.Request(URL)
    password = _read_password()
    if password:
        token = base64.b64encode(f"doczen:{password}".encode("utf-8")).decode("ascii")
        request.add_header("Authorization", f"Basic {token}")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read()
    except Exception:
        pass


if __name__ == "__main__":
    main()
