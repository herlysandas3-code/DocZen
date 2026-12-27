#!/usr/bin/env bash
set -e

cd "$(dirname "$0")"

# Pick Python 3.12 / 3.11 / 3.13 (handles CloudLinux/cPanel where default python3 is 3.6)
PY_BIN=""
for cand in /opt/alt/python312/bin/python3 /opt/alt/python311/bin/python3 /opt/alt/python313/bin/python3 python3.12 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    VER=$("$cand" -c 'import sys; print(sys.version_info[:2] >= (3, 10))' 2>/dev/null || echo "False")
    if [ "$VER" = "True" ]; then
      PY_BIN="$cand"
      break
    fi
  fi
done

if [ -z "$PY_BIN" ]; then
  echo "[Doczen] ERROR: Python 3.10+ not found."
  exit 1
fi
echo "[Doczen] Using Python: $PY_BIN ($($PY_BIN --version))"

# Install static ffmpeg/ffprobe into ./bin if missing on PATH
if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x "./bin/ffmpeg" ]; then
  echo "[Doczen] ffmpeg not found; downloading static Linux amd64 build into ./bin ..."
  mkdir -p ./bin
  TMP_DIR=$(mktemp -d)
  curl -L --fail https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz -o "$TMP_DIR/ffmpeg.tar.xz"
  tar -xJf "$TMP_DIR/ffmpeg.tar.xz" -C "$TMP_DIR"
  cp "$TMP_DIR"/ffmpeg-*-amd64-static/ffmpeg ./bin/ffmpeg
  cp "$TMP_DIR"/ffmpeg-*-amd64-static/ffprobe ./bin/ffprobe
  chmod +x ./bin/ffmpeg ./bin/ffprobe
  rm -rf "$TMP_DIR"
  echo "[Doczen] Installed static ffmpeg & ffprobe into ./bin/"
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[Doczen] Creating virtual environment and installing dependencies..."
  "$PY_BIN" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
fi

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"

echo "[Doczen] Starting server on http://${HOST}:${PORT}"
exec .venv/bin/python -m uvicorn app.main:app --host "$HOST" --port "$PORT"
