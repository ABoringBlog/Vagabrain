#!/bin/bash
# Image generation via stable-diffusion.cpp (CPU). Usage: run-image.sh <max|balanced|fast|chroma|lustify|pixelwave|bigasp|pony> "prompt" [W] [H] [steps]
# Optional env: IMAGE_SEED=<int> IMAGE_NEGATIVE=<text> IMAGE_DRY_RUN=1 (print sd-cli command only)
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
UPSCALE_MODEL="$ROOT/models/upscaler/4x-UltraSharp.pth"
thread_opt=()
thread_count="$detected_threads"
if [[ "${IMAGE_THREADS:-}" =~ ^[1-9][0-9]*$ ]]; then thread_count="$IMAGE_THREADS"; fi
if [[ "$thread_count" =~ ^[1-9][0-9]*$ ]]; then
  thread_opt=(--threads "$thread_count")
  [[ -n "${IMAGE_DRY_RUN:-}" ]] || echo "CPU threads: $thread_count" >>"$log"
fi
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
  run_sd "$SD" -M upscale -i "$in" --upscale-model "$UPSCALE_MODEL" \
    --upscale-repeats "$repeats" --upscale-tile-size 128 "${mmap_args[@]}" -o "$sd_out"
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
if python3 -c 'import json,os,sys; d=json.load(open(sys.argv[1])) if os.path.exists(sys.argv[1]) else {}; sys.exit(0 if d.get("mmap",True) else 1)' "$LOCALAI_DIR/config/memory-settings.json" 2>/dev/null; then mmap_args=(--mmap); fi
if [[ -z "${IMAGE_DRY_RUN:-}" ]]; then python3 "$ROOT/firstrun.py" --ensure-swap >/dev/null 2>&1 || true; fi
extra=()
[[ -n "${IMAGE_SEED:-}" ]] && extra+=(--seed "$IMAGE_SEED")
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
    run_sd "$SD" --diffusion-model "$ROOT/models/flux1-dev/flux1-dev-Q5_K_S.gguf" \
      --t5xxl "$ROOT/models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf" \
      --clip_l "$ROOT/models/flux1-dev/clip_l.safetensors" \
      --vae "$ROOT/models/flux1-dev/ae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" --cfg-scale 1.0 --guidance 3.5 \
      --params-backend disk "${mmap_args[@]}" --vae-tiling "${extra[@]}" -o "$out" ;;
  balanced)
    steps="${5:-28}"
    run_sd "$SD" -m "$ROOT/models/realvisxl-v5/RealVisXL_V5.0_fp16.safetensors" \
      -p "$prompt" -n "$negative" \
      -W "$W" -H "$H" --steps "$steps" --cfg-scale 5.0 --type q8_0 \
      --params-backend disk "${mmap_args[@]}" --vae-tiling "${extra[@]}" -o "$out" ;;
  fast)
    steps="${5:-6}"
    run_sd "$SD" -m "$ROOT/models/realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors" \
      -p "$prompt" -n "$negative" \
      -W "$W" -H "$H" --steps "$steps" --cfg-scale 1.5 --type q8_0 \
      --params-backend disk "${mmap_args[@]}" --vae-tiling "${extra[@]}" -o "$out" ;;
  chroma)
    steps="${5:-40}"
    run_sd "$SD" --diffusion-model "$ROOT/models/chroma1-hd/Chroma1-HD-Q8_0.gguf" \
      --t5xxl "$ROOT/models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf" \
      --vae "$ROOT/models/flux1-dev/ae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale 3.0 --sampling-method euler --scheduler beta \
      --extra-sample-args alpha=0.45,beta=0.45 \
      --params-backend disk "${mmap_args[@]}" --vae-tiling "${extra[@]}" -o "$out" ;;
  lustify)
    steps="${5:-8}"
    run_sd "$SD" --diffusion-model "$ROOT/models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors" \
      --llm "$ROOT/models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf" \
      --vae "$ROOT/models/lustify/wan_2.1_vae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale 1.0 --sampling-method euler --scheduler simple --flow-shift 1.15 \
      --params-backend disk "${mmap_args[@]}" --vae-tiling "${extra[@]}" -o "$out" ;;
  pixelwave)
    steps="${5:-4}"
    run_sd "$SD" --diffusion-model "$ROOT/models/pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf" \
      --t5xxl "$ROOT/models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf" \
      --clip_l "$ROOT/models/flux1-dev/clip_l.safetensors" \
      --vae "$ROOT/models/flux1-dev/ae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale 1.0 --sampling-method euler --scheduler flux \
      --params-backend disk "${mmap_args[@]}" --vae-tiling "${extra[@]}" -o "$out" ;;
  bigasp)
    steps="${5:-20}"
    run_sd "$SD" --diffusion-model "$ROOT/models/bigasp-3/3fph2juh_flux2klein9b.safetensors" \
      --llm "$ROOT/models/bigasp-3/Qwen3-8B-Q8_0.gguf" \
      --vae "$ROOT/models/bigasp-3/flux2-vae.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale 4.0 --sampling-method euler --scheduler flux2 \
      --params-backend disk "${mmap_args[@]}" --vae-tiling "${extra[@]}" -o "$out" ;;
  pony)
    steps="${5:-30}"
    run_sd "$SD" -m "$ROOT/models/cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors" \
      -p "$prompt" -n "$negative" -W "$W" -H "$H" --steps "$steps" \
      --cfg-scale 5.0 --clip-skip 2 --sampling-method dpm++2m --scheduler karras \
      --params-backend disk "${mmap_args[@]}" --vae-tiling "${extra[@]}" -o "$out" ;;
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
