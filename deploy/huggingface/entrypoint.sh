#!/bin/sh
set -eu

if [ -z "\${PVS_PUBLIC_HOST:-}" ]; then
  HF_HOST="\${HF_SPACE_HOST:-\${SPACE_HOST:-}}"
  PVS_PUBLIC_HOST="\${HF_HOST%%,*}"
  export PVS_PUBLIC_HOST
fi
if [ -z "\${PVS_PUBLIC_HOST:-}" ]; then
  echo "ERROR: Set PVS_PUBLIC_HOST to the exact Space hostname or ensure HF_SPACE_HOST is available." >&2
  exit 1
fi
case "$PVS_PUBLIC_HOST" in
  *://*|*/*|*\\?*|*\\#*|*\\**)
    echo "ERROR: PVS_PUBLIC_HOST must be one exact hostname without scheme, path, wildcard, or query." >&2
    exit 1
    ;;
esac
export PVS_PUBLIC_ORIGIN="https://$PVS_PUBLIC_HOST"

mkdir -p "$PVS_DATA_DIR" "$PVS_DATA_DIR/models" "$HF_HOME"
if [ "\${PVS_REQUIRE_PERSISTENT_DATA:-1}" = "1" ]; then
  if ! /app/.venv-web/bin/python -c 'import os,sys; sys.exit(0 if os.path.ismount("/data") else 1)'; then
    echo "ERROR: No persistent Hugging Face Storage Bucket is mounted at /data." >&2
    echo "Attach a private Bucket at /data, or set PVS_REQUIRE_PERSISTENT_DATA=0 to accept data loss after restart/sleep." >&2
    exit 1
  fi
else
  echo "WARNING: /data may be ephemeral; models, voices, history, and generated audio can be lost after restart/sleep." >&2
fi

echo "Starting Vajin on 0.0.0.0:7860"
echo "Public Space host: $PVS_PUBLIC_HOST"
echo "Application data: $PVS_DATA_DIR"
exec /app/.venv-web/bin/uvicorn backend.app:create_app --factory --host 0.0.0.0 --port 7860
