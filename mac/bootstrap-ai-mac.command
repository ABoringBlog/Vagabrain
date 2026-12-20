#!/bin/bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
if [[ -z "${AI_ROOT:-}" ]]; then
  for candidate in "$HERE/.." /Volumes/AI /Volumes/ai /Volumes/AI_ROOT "$HOME/Volumes/AI"; do
    if [[ -f "$candidate/chat.py" && -d "$candidate/models" ]]; then
      AI_ROOT="$candidate"
      break
    fi
  done
fi
if [[ -z "${AI_ROOT:-}" || ! -f "$AI_ROOT/chat.py" ]]; then
  echo "AI program folder not found. Open mac/bootstrap-ai-mac.command inside the USB program folder, or set AI_ROOT to it."
  echo 'Example: AI_ROOT="/Volumes/AI" bash ~/Documents/ai-mac/bootstrap-ai-mac.command'
  exit 1
fi
export AI_ROOT
exec python3 -B "$HERE/ai-mac.py" "$@"
