#!/usr/bin/env bash
set -euo pipefail

# Safe restart workflow:
#   1. Run full unit & integration tests (pytest)
#   2. Run offline `somebody check` (config, corpus.lock.json, stickers, engine load)
#   3. Restart service gracefully (systemd unit or PID file with SIGTERM drain)

DATA_DIR="${1:-${SOMEBODY_DATA_DIR:-./data}}"
PROVIDERS_FILE="${2:-${SOMEBODY_PROVIDERS_FILE:-}}"
SERVICE_NAME="${SOMEBODY_SYSTEMD_SERVICE:-somebody.service}"
LOCK_FILE="${SOMEBODY_LOCK_FILE:-./runtime/somebody.lock}"

echo "[1/3] Running test suite..."
uv run pytest

echo "[2/3] Running pre-restart verification on ${DATA_DIR}..."
if [[ -n "${PROVIDERS_FILE}" && -f "${PROVIDERS_FILE}" ]]; then
  uv run somebody check --data-dir "${DATA_DIR}" --providers "${PROVIDERS_FILE}"
else
  uv run somebody check --data-dir "${DATA_DIR}"
fi

echo "[3/3] Restarting somebody service..."
if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files "${SERVICE_NAME}" >/dev/null 2>&1; then
  systemctl restart "${SERVICE_NAME}"
  systemctl status "${SERVICE_NAME}" --no-pager
elif [[ -f "${LOCK_FILE}" ]]; then
  OLD_PID="$(cat "${LOCK_FILE}" | tr -d '[:space:]')"
  if [[ -n "${OLD_PID}" ]] && kill -0 "${OLD_PID}" 2>/dev/null; then
    echo "Sending SIGTERM to PID ${OLD_PID} for graceful drain..."
    kill -TERM "${OLD_PID}"
    for _ in $(seq 1 60); do
      if ! kill -0 "${OLD_PID}" 2>/dev/null; then
        break
      fi
      sleep 1
    done
    if kill -0 "${OLD_PID}" 2>/dev/null; then
      echo "Process ${OLD_PID} still draining; please wait for completion before launching a new process."
      exit 1
    fi
  fi
  echo "Previous instance stopped cleanly. Start new instance with: uv run somebody serve --data-dir ${DATA_DIR}"
else
  echo "Pre-checks passed. No active systemd service or lock PID detected; start with:"
  echo "  uv run somebody serve --data-dir ${DATA_DIR}"
fi
