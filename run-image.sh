#!/bin/bash
# Image generation via stable-diffusion.cpp (CPU). Usage: run-image.sh <max|balanced|fast|chroma|lustify|pixelwave|bigasp|pony> "prompt" [W] [H] [steps]
# Optional env: IMAGE_SEED=<int> IMAGE_NEGATIVE=<text> IMAGE_CFG=<float, replaces tier cfg> IMAGE_DRY_RUN=1 (print sd-cli command only)
# IMAGE_UPSCALE=1: after a successful generation, also run the ESRGAN upscaler
# (IMAGE_UPSCALE_FACTOR=2|4|8|16, default 4).
# Standalone upscale: run-image.sh upscale <input.png> [output.png] [factor]
# The ESRGAN model is natively 4x: 2x = 4x then half-size, 8x = 16x then
# half-size, 16x = two ESRGAN passes. Only powers of two are accepted.
set -uo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
export PYTHONDONTWRITEBYTECODE=1
LOCALAI_DIR="$(python3 -B "$ROOT/local_storage.py" show)" || exit 1
SD="$ROOT/runtime/sd-cpp/sd-cli"
tier="${1:-fast}"; prompt="${2:-a photorealistic portrait, natural light}"
W="${3:-1024}"; H="${4:-1024}"
if [[ -z "${IMAGE_DRY_RUN:-}" ]]; then python3 -B "$ROOT/local_storage.py" ensure >/dev/null || exit 1; fi
ts="$(date +%Y%m%d-%H%M%S)"
out="$LOCALAI_DIR/images/${tier}-${ts}.png"
log="$LOCALAI_DIR/logs/image-${ts}.log"
[[ "$tier" != upscale ]] && echo "Tier: $tier  Size: ${W}x${H}  Output: $out"
echo "LOG: $log"
detected_threads=""
cpu_summary=""
if [[ -f "$ROOT/cpu_backend.py" ]]; then
  IFS=$'\t' read -r detected_threads cpu_summary < <(python3 -B "$ROOT/cpu_backend.py" --image) || true
fi
if [[ -z "${IMAGE_DRY_RUN:-}" ]]; then {
  echo "time: $(date '+%Y-%m-%d %H:%M:%S') tier: $tier size: ${W}x${H}"
  [[ -z "$cpu_summary" ]] || echo "$cpu_summary"
  echo "prompt: $prompt"
} >>"$log" 2>/dev/null || true; fi
negative="${IMAGE_NEGATIVE:-bad hands, bad anatomy, ugly, deformed, blurry}"
if [[ -n "${IMAGE_CFG:-}" ]] && ! python3 -c 'import os,sys; v=float(os.environ["IMAGE_CFG"]); sys.exit(0 if 0 < v <= 100 else 1)' 2>/dev/null; then
  echo "FAILED: IMAGE_CFG must be a number >0 and <=100 (got: $IMAGE_CFG)"; exit 2
fi
UPSCALE_MODEL="$ROOT/models/upscaler/4x-UltraSharp.pth"
thread_opt=()
thread_count="$detected_threads"
if [[ "${IMAGE_THREADS:-}" =~ ^[1-9][0-9]*$ ]]; then thread_count="$IMAGE_THREADS"; fi
if [[ "$thread_count" =~ ^[1-9][0-9]*$ ]]; then
  thread_opt=(--threads "$thread_count")
  [[ -n "${IMAGE_DRY_RUN:-}" ]] || echo "CPU threads: $thread_count" >>"$log"
fi
# Threads bounded by the effective memory budget (one per 256MiB,
# never above CPU count): IMAGE_THREADS/detected counts are honoured
# only within that bound, so a 1GB cap cannot be blown by thread
# workspace. memory_cap.py is standalone; awk env-cap clamp is the
# last resort when even it fails.
bounded_thread_opt() {
  local bounded=()
  read -r -a bounded <<< "$(python3 -B "$ROOT/memory_cap.py" --bounded-threads --settings "$LOCALAI_DIR/config/memory-settings.json" 2>/dev/null)" || true
  if [[ ${#bounded[@]} -eq 2 && "${bounded[0]}" == "--threads" && "${bounded[1]}" =~ ^[1-9][0-9]*$ ]]; then
    thread_opt=("${bounded[@]}")
    return 0
  fi
  if [[ -n "${IMAGE_MEMORY_BUDGET_GB:-}" && "$thread_count" =~ ^[1-9][0-9]*$ ]]; then
    local limit
    limit="$(printf '%s' "$IMAGE_MEMORY_BUDGET_GB" | awk '{v=tolower($0); sub(/(gib|gb|g)[[:space:]]*$/,"",v); if (v ~ /^[0-9]*\.?[0-9]+$/ && v+0>0 && v+0<=1024) {n=int(v*4); if (n<1) n=1; print n}}')"
    if [[ "$limit" =~ ^[1-9][0-9]*$ && "$thread_count" -gt "$limit" ]]; then
      thread_opt=(--threads "$limit")
      return 0
    fi
  fi
  # Unknown budget (memory_cap failed, no readable env cap):
  # fail closed to one thread instead of the detected count.
  thread_opt=(--threads 1)
}
run_upscale() {
  local in="$1" out_up="$2" factor="${3:-4}" repeats half=0
  case "$factor" in
    2) repeats=1; half=1;;
    4) repeats=1;;
    8) repeats=2; half=1;;
    16) repeats=2;;
    *) echo "FAILED upscale factor must be 2, 4, 8 or 16 (got: $factor)"; return 2;;
  esac
  if [[ ! -f "$UPSCALE_MODEL" ]]; then echo "FAILED upscale model missing: $UPSCALE_MODEL"; return 1; fi
  local sd_out="$out_up"
  [[ $half -eq 1 ]] && sd_out="${out_up%.png}-tmp.png"
  echo "Upscaling ${factor}x: $in -> $out_up"
  # Menu-G cap bound: missing --max-ram is unbounded in sd.cpp, so an
  # unbounded upscale would silently lift the cap generation honours.
  local upscale_mem_args=(--params-backend disk)
  local max_ram_args=()
  read -r -a max_ram_args <<< "$(python3 -B "$ROOT/memory_cap.py" --fallback-max-ram --settings "$LOCALAI_DIR/config/memory-settings.json" 2>/dev/null)" || true
  if [[ ${#max_ram_args[@]} -eq 0 && -n "${IMAGE_MEMORY_BUDGET_GB:-}" ]]; then
    local cap_gib
    cap_gib="$(printf '%s' "$IMAGE_MEMORY_BUDGET_GB" | awk '{v=tolower($0); sub(/(gib|gb|g)[[:space:]]*$/,"",v); if (v ~ /^[0-9]*\.?[0-9]+$/ && v+0>0 && v+0<=1024) {b=v*1073741824; r=b/12; if (r<50331648) r=50331648; if (r>100663296) r=100663296; if (r>b/2) r=b/2; m=int((b-r)/1073741824*1000)/1000; if (m<0.001) m=0.001; printf "%.3f", m}}')"
    [[ -n "$cap_gib" ]] && max_ram_args=(--max-ram "$cap_gib")
  fi
  # No readable cap at all: fail closed at the planner floor
  # instead of unbounded (missing --max-ram in sd.cpp).
  [[ ${#max_ram_args[@]} -eq 0 ]] && max_ram_args=(--max-ram 0.001)
  upscale_mem_args+=("${max_ram_args[@]}")
  bounded_thread_opt
  run_sd "$SD" -M upscale -i "$in" --upscale-model "$UPSCALE_MODEL" \
    --upscale-repeats "$repeats" --upscale-tile-size 128 "${upscale_mem_args[@]}" "${mmap_args[@]}" -o "$sd_out"
  local urc=$?
  if [[ -n "${IMAGE_DRY_RUN:-}" ]]; then
    [[ $half -eq 1 ]] && echo "DRY-RUN: python3 $ROOT/png_half.py $sd_out $out_up"
    echo "UPSCALED: $out_up"; return 0
  fi
  if [[ $urc -eq 0 && $half -eq 1 && -f "$sd_out" ]]; then
    if python3 "$ROOT/png_half.py" "$sd_out" "$out_up" >>"$log" 2>&1; then
      rm -f "$sd_out"
    else
      urc=1
    fi
  fi
  if [[ $urc -eq 0 && -f "$out_up" ]]; then echo "UPSCALED: $out_up"; else echo "FAILED upscale rc=$urc"; echo "LOG: $log"; fi
  return $urc
}
mmap_args=()
mmap_enabled=0
if python3 -c 'import json,os,sys; d=json.load(open(sys.argv[1])) if os.path.exists(sys.argv[1]) else {}; sys.exit(0 if d.get("mmap",True) else 1)' "$LOCALAI_DIR/config/memory-settings.json" 2>/dev/null; then mmap_args=(--mmap); mmap_enabled=1; fi
# Extreme-memory planner (parity with portable_image_runner.py): placement/
# budget/tiling args from the actual machine + model files, replacing the
# fixed placement flags. Any planner failure falls back to exact
# segmented VAE flags (never blend tiling) so the menu never breaks.
planner_args=()
compute_planner_args() {
  local plan_steps="$1" encoded; shift
  planner_args=()
  # JSON format preserves paths containing spaces. A planner refusal
  # (bounded 1/2GiB plan infeasible) must reach the caller: exit 2,
  # never degrade into an unbounded fallback run.
  encoded=$(python3 -B "$ROOT/runner_integration.py" --root "$ROOT" --tier "$tier" --width "$W" --height "$H" --steps "$plan_steps" --mmap "$mmap_enabled" --format json -- "$@") || exit 2
  mapfile -d '' -t planner_args < <(python3 -c 'import json,sys; sys.stdout.buffer.write(b"".join(v.encode()+bytes(1) for v in json.load(sys.stdin)))' <<< "$encoded")
  [[ ${#planner_args[@]} -gt 0 ]] || exit 2
  # Planner --threads supersedes thread_opt.
  local tok
  for tok in "${planner_args[@]}"; do
    if [[ "$tok" == "--threads" ]]; then thread_opt=(); break; fi
  done
}
if [[ -z "${IMAGE_DRY_RUN:-}" ]]; then python3 "$ROOT/firstrun.py" --ensure-swap >/dev/null 2>&1 || true; fi
extra=()
[[ -n "${IMAGE_SEED:-}" ]] && extra+=(--seed "$IMAGE_SEED")
if [[ -n "${IMAGE_INIT_IMG:-}" ]]; then
  if [[ -z "${IMAGE_DRY_RUN:-}" && ! -f "$IMAGE_INIT_IMG" ]]; then echo "FAILED init image missing: $IMAGE_INIT_IMG"; exit 1; fi
  extra+=(--init-img "$IMAGE_INIT_IMG" --strength "${IMAGE_STRENGTH:-0.75}")
fi
run_sd() {
  local sd_bin="$1"
  shift
  if [[ -n "${IMAGE_DRY_RUN:-}" ]]; then printf 'DRY-RUN:'; printf ' %q' "$sd_bin" "${thread_opt[@]}" "$@"; printf '\n'; return 0; fi
  # Line-buffer sd-cli so progress reaches the UI as it happens, not at exit.
  # Tee full stdout+stderr to the log file so real errors survive failure;
  # PIPESTATUS[0] keeps sd-cli's own exit code.
  if command -v stdbuf >/dev/null 2>&1; then
    stdbuf -oL -eL "$sd_bin" "${thread_opt[@]}" "$@" 2>&1 | tee -p -a "$log"
  else
    "$sd_bin" "${thread_opt[@]}" "$@" 2>&1 | tee -p -a "$log"
  fi
  return "${PIPESTATUS[0]}"
}
if [[ "$tier" == upscale ]]; then
  in_img="${2:-}"
  if [[ -z "$in_img" || ! -f "$in_img" ]]; then echo "Usage: $0 upscale <input.png> [output.png]" >&2; exit 2; fi
  factor="${4:-${IMAGE_UPSCALE_FACTOR:-4}}"
  out="${3:-$LOCALAI_DIR/images/$(basename "${in_img%.png}")-${factor}x.png}"
  case "$out" in "$ROOT"/*) out="$LOCALAI_DIR/images/$(basename "$out")";; esac
  echo "Tier: upscale  Input: $in_img  Output: $out  Factor: ${factor}x"
  run_upscale "$in_img" "$out" "$factor"
  rc=$?
  [[ -n "${IMAGE_DRY_RUN:-}" ]] || echo "exit_code: $rc" >>"$log" 2>/dev/null || true
  if [[ $rc -eq 0 ]]; then echo "DONE: $out"; else echo "FAILED rc=$rc"; echo "LOG: $log"; fi
  exit $rc
fi
if [[ -z "${IMAGE_DRY_RUN:-}" ]]; then
  python3 -B "$ROOT/image_chat.py" --check-model "$tier" || {
    echo "FAILED: model is not ready"
    exit 1
  }
fi
case "$tier" in
  max)
    steps="${5:-20}"
    compute_planner_args "$steps" --diffusion-model models/flux1-dev/flux1-dev-Q5_K_S.gguf --t5xxl models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf --clip_l models/flux1-dev/clip_l.safetensors --vae models/flux1-dev/ae.safetensors --cfg-scale "${IMAGE_CFG:-1.0}" --guidance 3.5
    run_sd "$SD" --diffusion-model "$ROOT/models/flux1-dev/flux1-dev-Q5_K_S.gguf" \
      --t5xxl "$ROOT/models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf" \
      --clip_l "$ROOT/models/flux1-dev/clip_l.safetensors" \
      --vae "$ROOT/models/flux1-dev/ae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" --cfg-scale "${IMAGE_CFG:-1.0}" --guidance 3.5 \
      "${planner_args[@]}" "${extra[@]}" -o "$out" ;;
  balanced)
    steps="${5:-28}"
    compute_planner_args "$steps" -m models/realvisxl-v5/RealVisXL_V5.0_fp16.safetensors --cfg-scale "${IMAGE_CFG:-5.0}" --type q8_0
    run_sd "$SD" -m "$ROOT/models/realvisxl-v5/RealVisXL_V5.0_fp16.safetensors" \
      -p "$prompt" -n "$negative" \
      -W "$W" -H "$H" --steps "$steps" --cfg-scale "${IMAGE_CFG:-5.0}" --type q8_0 \
      "${planner_args[@]}" "${extra[@]}" -o "$out" ;;
  fast)
    steps="${5:-6}"
    compute_planner_args "$steps" -m models/realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors --cfg-scale "${IMAGE_CFG:-1.5}" --type q8_0
    run_sd "$SD" -m "$ROOT/models/realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors" \
      -p "$prompt" -n "$negative" \
      -W "$W" -H "$H" --steps "$steps" --cfg-scale "${IMAGE_CFG:-1.5}" --type q8_0 \
      "${planner_args[@]}" "${extra[@]}" -o "$out" ;;
  chroma)
    steps="${5:-40}"
    compute_planner_args "$steps" --diffusion-model models/chroma1-hd/Chroma1-HD-Q8_0.gguf --t5xxl models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf --vae models/flux1-dev/ae.safetensors --cfg-scale "${IMAGE_CFG:-3.0}"
    run_sd "$SD" --diffusion-model "$ROOT/models/chroma1-hd/Chroma1-HD-Q8_0.gguf" \
      --t5xxl "$ROOT/models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf" \
      --vae "$ROOT/models/flux1-dev/ae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale "${IMAGE_CFG:-3.0}" --sampling-method euler --scheduler beta \
      --extra-sample-args alpha=0.45,beta=0.45 \
      "${planner_args[@]}" "${extra[@]}" -o "$out" ;;
  lustify)
    steps="${5:-8}"
    compute_planner_args "$steps" --diffusion-model models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors --llm models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf --vae models/lustify/wan_2.1_vae.safetensors --cfg-scale "${IMAGE_CFG:-1.0}"
    run_sd "$SD" --diffusion-model "$ROOT/models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors" \
      --llm "$ROOT/models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf" \
      --vae "$ROOT/models/lustify/wan_2.1_vae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale "${IMAGE_CFG:-1.0}" --sampling-method euler --scheduler simple --flow-shift 1.15 \
      "${planner_args[@]}" "${extra[@]}" -o "$out" ;;
  pixelwave)
    steps="${5:-4}"
    compute_planner_args "$steps" --diffusion-model models/pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf --t5xxl models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf --clip_l models/flux1-dev/clip_l.safetensors --vae models/flux1-dev/ae.safetensors --cfg-scale "${IMAGE_CFG:-1.0}"
    run_sd "$SD" --diffusion-model "$ROOT/models/pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf" \
      --t5xxl "$ROOT/models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf" \
      --clip_l "$ROOT/models/flux1-dev/clip_l.safetensors" \
      --vae "$ROOT/models/flux1-dev/ae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale "${IMAGE_CFG:-1.0}" --sampling-method euler --scheduler flux \
      "${planner_args[@]}" "${extra[@]}" -o "$out" ;;
  bigasp)
    steps="${5:-20}"
    compute_planner_args "$steps" --diffusion-model models/bigasp-3/3fph2juh_flux2klein9b.safetensors --llm models/bigasp-3/Qwen3-8B-Q8_0.gguf --vae models/bigasp-3/flux2-vae.safetensors --cfg-scale "${IMAGE_CFG:-4.0}"
    run_sd "$SD" --diffusion-model "$ROOT/models/bigasp-3/3fph2juh_flux2klein9b.safetensors" \
      --llm "$ROOT/models/bigasp-3/Qwen3-8B-Q8_0.gguf" \
      --vae "$ROOT/models/bigasp-3/flux2-vae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale "${IMAGE_CFG:-4.0}" --sampling-method euler --scheduler flux2 \
      "${planner_args[@]}" "${extra[@]}" -o "$out" ;;
  pony)
    steps="${5:-30}"
    compute_planner_args "$steps" -m models/cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors --cfg-scale "${IMAGE_CFG:-5.0}"
    run_sd "$SD" -m "$ROOT/models/cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale "${IMAGE_CFG:-5.0}" --clip-skip 2 --sampling-method dpm++2m --scheduler karras \
      "${planner_args[@]}" "${extra[@]}" -o "$out" ;;
  *) echo "Usage: $0 <max|balanced|fast|chroma|lustify|pixelwave|bigasp|pony> \"prompt\" [W] [H] [steps]" >&2; exit 2;;
esac
rc=$?
if [[ $rc -eq 0 && "${IMAGE_UPSCALE:-}" == 1 ]]; then
  echo "DONE: $out"
  factor="${IMAGE_UPSCALE_FACTOR:-4}"
  run_upscale "$out" "${out%.png}-${factor}x.png" "$factor"
  rc=$?
  [[ -n "${IMAGE_DRY_RUN:-}" ]] || echo "exit_code: $rc" >>"$log" 2>/dev/null || true
  exit $rc
fi
[[ -n "${IMAGE_DRY_RUN:-}" ]] || echo "exit_code: $rc" >>"$log" 2>/dev/null || true
if [[ -n "${IMAGE_DRY_RUN:-}" ]]; then echo "DONE: $out"; elif [[ $rc -eq 0 && -f "$out" ]]; then echo "DONE: $out"; else echo "FAILED rc=$rc"; echo "LOG: $log"; fi
exit $rc
