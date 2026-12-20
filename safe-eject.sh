#!/usr/bin/env bash
# Safe shutdown for the portable NAS AI EXT4 partition.
set -euo pipefail
UUID="0a9dbff9-35b1-4eca-96d9-0f2cb7351eab"

die() { printf 'ERROR: %s\nDo not disconnect the SSD.\n' "$*" >&2; exit 1; }
verify_mount() {
    [[ "$(findmnt -n -o UUID --mountpoint "$ROOT" 2>/dev/null)" == "$UUID" ]] ||
        die "AI partition UUID or mountpoint does not match: $ROOT"
    [[ "$(findmnt -n -o FSTYPE --mountpoint "$ROOT" 2>/dev/null)" == ext4 ]] ||
        die "Expected EXT4 at $ROOT"
}
if [[ "${1:-}" != "--internal-stage" ]]; then
    [[ $# -le 1 ]] || die "Usage: safe-eject.sh [--check|--poweroff]"
    case "${1:-}" in ""|--check|--poweroff) ;; *) die "Unknown option: $1";; esac
    ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
    verify_mount
    if [[ "${1:-}" == --check ]]; then
        printf 'PASS: AI EXT4 partition UUID=%s mounted at %s\n' "$UUID" "$ROOT"
        exit 0
    fi
    [[ $EUID -eq 0 ]] || die "Run as root (sudo) from outside the AI partition"
    # Execute the remaining steps from RAM/system storage, not from the disk
    # that is about to be unmounted.
    tmp="$(mktemp /tmp/nas-ai-eject.XXXXXXXX)"
    cp -- "${BASH_SOURCE[0]}" "$tmp"
    chmod 700 "$tmp"
    cd /
    exec /bin/bash "$tmp" --internal-stage "$ROOT" "${1:-}"
fi

ROOT="$2"
MODE="${3:-}"
[[ $EUID -eq 0 ]] || die "Root required"
[[ "$ROOT" != / ]] || die "Refusing to unmount the root filesystem"
cd /
trap 'rm -f -- "${BASH_SOURCE[0]}"' EXIT
verify_mount

# Refuse to interrupt the active installation pipeline. The downloader has
# its own completion/unmount procedure and can otherwise retry after a kill.
for proc in /proc/[0-9]*/cmdline; do
    if tr '\0' '\n' < "$proc" 2>/dev/null | grep -Eq '(^|/)(deploy_ai\.py|finish\.sh|report\.py)$'; then
        die "Deployment/download pipeline is still active. Finish or stop it cleanly first."
    fi
done

engine_pids() {
    local proc target
    for proc in /proc/[0-9]*/exe; do
        target="$(readlink "$proc" 2>/dev/null)" || continue
        case "$target" in
            "$ROOT"/runtime/*/bmoe-server|"$ROOT"/runtime/*/bmoe-cli|"$ROOT"/runtime/*/bmoe-server\ \(deleted\)|"$ROOT"/runtime/*/bmoe-cli\ \(deleted\))
                proc="${proc#/proc/}"
                printf '%s\n' "${proc%/exe}"
                ;;
        esac
    done
}
printf 'Stopping inference processes on %s...\n' "$ROOT"
mapfile -t pids < <(engine_pids)
for pid in "${pids[@]}"; do
    # Recheck the executable before signaling in case the PID was reused.
    case "$(readlink "/proc/$pid/exe" 2>/dev/null || true)" in
        "$ROOT"/runtime/*/bmoe-server|"$ROOT"/runtime/*/bmoe-cli|"$ROOT"/runtime/*/bmoe-server\ \(deleted\)|"$ROOT"/runtime/*/bmoe-cli\ \(deleted\))
            kill -TERM "$pid" 2>/dev/null || true ;;
    esac
done
for ((i=0; i<60; i++)); do
    [[ -n "$(engine_pids)" ]] || break
    sleep 1
done
[[ -z "$(engine_pids)" ]] || die "Inference did not exit gracefully. No forced termination or unmount performed."
printf 'Inference stopped. Synchronizing filesystem...\n'
sync || die "Filesystem synchronization failed"
verify_mount
if ! umount -- "$ROOT"; then
    if command -v fuser >/dev/null 2>&1; then fuser -vm "$ROOT" >&2 || true; fi
    die "Partition is busy. Close other terminals, downloads and applications using it; then retry."
fi
if findmnt -n --mountpoint "$ROOT" >/dev/null 2>&1; then
    die "Partition still appears mounted"
fi
sync || die "Final synchronization failed"
printf 'SUCCESS: AI partition unmounted.\n'
if [[ "$MODE" == --poweroff ]]; then
    printf 'Shutting down this Linux system. Wait for the VM/host to fully stop before unplugging.\n'
    poweroff || die "Poweroff failed. Shut down the Linux system manually."
else
    printf 'For USB/raw-disk passthrough: disconnect the device from the VM or shut the VM down before unplugging.\n'
fi
