#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

HOST="${HOST:-127.0.0.1}"

if [ -z "${PORT:-}" ]; then
  PORT=8765
  for candidate in 8765 8766 8767 8768 8769 8770 8771 8772 8773 8774 8775; do
    if ! lsof -iTCP:"${candidate}" -sTCP:LISTEN -t >/dev/null 2>&1; then
      PORT="${candidate}"
      break
    fi
  done
fi

if [ ! -d ".venv" ]; then
  echo "找不到 .venv，正在建立 Python 虛擬環境並安裝依賴..."
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
fi

echo "正在啟動 HKSRT 香港字幕工作站 (http://${HOST}:${PORT}) ..."
(sleep 1.5 && open "http://${HOST}:${PORT}" 2>/dev/null || true) &
exec .venv/bin/uvicorn backend.main:app --host "${HOST}" --port "${PORT}"
