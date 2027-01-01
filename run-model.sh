#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export PYTHONDONTWRITEBYTECODE=1
LOCALAI_DIR="$(python3 -B "$ROOT/local_storage.py" show)" || exit 1
ENGINE="$ROOT/runtime/bmoe-cli-v0.56.0-linux-x86_64/bmoe-server"
CUSTOM=0
case "${1:-}" in
  fast) MODEL="$ROOT/models/qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf";;
  balanced) MODEL="$ROOT/models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf";;
  max) MODEL="$ROOT/models/qwen35-397b/Qwen3.5-397B-A17B-Opus-4.6-Reasoning-Uncensored-Q3_K_M.gguf";;
  custom:*)
    CUSTOM=1
    # Deployed model from the registry (portable USB copy): resolve its
    # relative path against this program folder, wherever it lives.
    # Dense custom GGUF runs on llama-server, not the MoE engine.
    MODEL="$(python3 -B - "$ROOT" "${1#custom:}" <<'PYEOF'
import json,sys
from pathlib import Path
root=Path(sys.argv[1]); ident=sys.argv[2]
try:
    reg=json.loads((root/"config/custom-models.json").read_text(encoding="utf-8"))
except Exception:
    sys.exit(1)
entry=next((e for e in reg if e.get("id")==ident and e.get("type")=="text"),None)
if entry is None:
    sys.exit(1)
path=Path(entry["path"])
print(path if path.is_absolute() else root/path)
PYEOF
)" || { echo "Custom text model not found: $1"; exit 1; }
    ENGINE="$ROOT/runtime/llama/llama-server"
    ;;
  *) echo "Usage: $0 fast|balanced|max|custom:<id>"; exit 2;;
esac
[[ -x "$ENGINE" && -f "$MODEL" ]] || { echo "Engine or model missing"; exit 1; }
export LD_LIBRARY_PATH="$(dirname "$ENGINE")${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
shift
context=16384
port_file=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --ctx-size)
      [[ $# -ge 2 ]] || { echo "Missing context size"; exit 2; }
      case "$2" in 4096|8192|16384|32768|65536) context="$2";; *) echo "Invalid context size"; exit 2;; esac
      shift 2;;
    --port-file)
      [[ $# -ge 2 && -n "$2" ]] || { echo "Missing port file"; exit 2; }
      port_file="$2"; shift 2;;
    *) echo "Invalid launcher option: $1"; exit 2;;
  esac
done
python3 "$ROOT/firstrun.py" --ensure-swap >/dev/null 2>&1 || true
mmap_args=()
# bmoe/llama mmap is default; explicit flag when supported, --no-mmap when off
if python3 -c 'import json,os,sys; d=json.load(open(sys.argv[1])) if os.path.exists(sys.argv[1]) else {}; sys.exit(0 if d.get("mmap",True) else 1)' "$LOCALAI_DIR/config/memory-settings.json" 2>/dev/null; then mmap_args=(--mmap); else mmap_args=(--no-mmap); fi
# drop flag if engine does not advertise it (mmap stays engine default)
if ! "$ENGINE" --help 2>&1 | grep -q -- "${mmap_args[0]}"; then mmap_args=(); fi
if [[ "$CUSTOM" == 1 ]]; then
  # Dense custom GGUF via llama-server; --no-repack avoids a second
  # full-size CPU buffer so mmap streaming fits 8/16GB machines.
  if [[ "${mmap_args[0]:-}" == "--no-mmap" ]]; then load_mode=none; else load_mode=mmap; fi
  args=(--load-mode "$load_mode" --no-repack -m "$MODEL" --ctx-size "$context" --host 127.0.0.1 --port 8765)
else
  args=(--auto "${mmap_args[@]}" -m "$MODEL" --ctx-size "$context" --host 127.0.0.1 --port 8765)
fi
if [[ -n "$port_file" ]]; then
  if [[ "$CUSTOM" == 1 ]]; then printf '8765' > "$port_file"; else args+=(--port-file "$port_file"); fi
fi
if [[ -f "$ROOT/cpu_backend.py" ]]; then
  python3 "$ROOT/cpu_backend.py" --brief >&2
fi
exec flock -n -F "$LOCALAI_DIR/config/.inference.lock" "$ENGINE" "${args[@]}"
