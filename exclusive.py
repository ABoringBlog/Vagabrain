#!/usr/bin/env python3
"""AI 独占模式：停止 NAS 应用服务给 AI 让 CPU+内存，退出后按记录恢复。
用法: exclusive.py on|off|status [--dry-run]
- 能停则停释放内存：容器 docker stop -t 30（优雅停，已 Paused 的不记）；
  systemd 应用服务 systemctl stop；定时器 stop（nas-monitor* 除外，靠标志文件跳过故障判定）；
  libvirt 域 virsh managedsave（内存写盘释放），失败降级 virsh suspend 并记录模式。
- 只记录原本在跑且成功停下的，恢复时只恢复这些；恢复顺序：存储/网络→数据库→应用→定时器。
  SSH/网络/内核/docker 守护进程不动。
- ntfy 复用 /etc/nas-monitor.env 通道；标志 /var/lib/nas-monitor/exclusive.flag。
"""
import json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
import local_storage as storage
STATE = storage.path("config/exclusive-state.json")
FLAG = Path("/var/lib/nas-monitor/exclusive.flag")
ENV_FILE = Path("/etc/nas-monitor.env")

# 应用层 systemd 服务（可冻结/停止）；基础设施不在此列
APP_SERVICES = [
    "atv3-docker.service", "atv3-icloud-direct.service", "atv3-icloud-idle.service",
    "atv3-icloud-photos.service", "atv3-icloud-video.service",
    "atv3-icloud-wayland-capture.service", "folia-capture-lifecycle.service",
    "jellyfin-archived-poster-sync.service", "jellyfin-auto-archiver.service",
    "mac-lab-81-vm.service", "mac-lab-vnc-81.service", "mac-lab-vnc-ppc.service",
    "mac-lab-x11vnc81.service", "mac-lab-x81.service", "mac-lab.service",
    "media-downloader-aria2.service", "media-downloader-controller.service",
    "media-downloader.service", "mediadl-hardcoded-ocr.service",
    "mediarenamer-dashboard.service", "mediarenamer-whisper.service",
    "transcodemanager-manager.service", "transcodemanager-nas-worker.service",
    "retroarch-wake.service", "nginx.service", "php8.4-fpm.service",
    "openmediavault-engined.service", "smbd.service", "wsdd-server.service",
    "collectd.service", "monit.service", "postfix.service",
]
KEEP_TIMERS = {"nas-monitor.timer", "nas-monitor-watchdog.timer"}

# 恢复顺序分级：0 存储/网络 → 1 数据库 → 2 应用（定时器最后单独恢复）
INFRA_SERVICES = {
    "smbd.service", "wsdd-server.service", "nginx.service", "php8.4-fpm.service",
    "openmediavault-engined.service", "collectd.service", "monit.service",
    "postfix.service",
}
DB_HINTS = ("postgres", "mysql", "mariadb", "redis", "mongo", "-db", "_db", "database")

def restore_rank(name):
    if name in INFRA_SERVICES:
        return 0
    if any(h in name.lower() for h in DB_HINTS):
        return 1
    return 2

def by_restore_order(names):
    return sorted(names, key=lambda n: (restore_rank(n), n))

DRY = "--dry-run" in sys.argv

def run(cmd, timeout=120):
    if DRY:
        print(f"  [dry-run] {' '.join(cmd)}")
        return 0, ""
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()

def query(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return p.stdout.strip()
    except Exception:
        return ""

def notify(title, body, priority="3", tags="pause_button"):
    if DRY:
        print(f"  [dry-run] ntfy 通知：{title} — {body}")
        return
    env = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    server, topic = env.get("NTFY_SERVER", "").rstrip("/"), env.get("NTFY_TOPIC", "")
    if not server or not topic:
        print("  ntfy 配置缺失，跳过通知")
        return
    subprocess.run(["curl", "-fsS", "-X", "POST", "-H", f"Title: {title}",
                    "-H", f"Priority: {priority}", "-H", f"Tags: {tags}",
                    "--data-binary", body, f"{server}/{topic}"],
                   capture_output=True, timeout=20)

def discover():
    containers = []
    for line in query(["docker", "ps", "--format", "{{.Names}}|{{.Status}}"]).splitlines():
        if "|" in line:
            name, status = line.split("|", 1)
            if "Paused" not in status:
                containers.append(name)
    services = [s for s in APP_SERVICES
                if query(["systemctl", "is-active", s]) == "active"]
    timers = []
    for line in query(["systemctl", "list-timers", "--all", "--no-pager", "--plain"]).splitlines():
        for tok in line.split():
            if tok.endswith(".timer") and tok not in KEEP_TIMERS:
                if query(["systemctl", "is-active", tok]) == "active":
                    timers.append(tok)
    vms = []
    for l in query(["virsh", "list", "--state-running"]).splitlines():
        parts = l.rsplit(None, 1)
        if len(parts) == 2 and parts[1] == "running":
            name = parts[0].strip().split(None, 1)
            if len(name) == 2 and name[0].isdigit():
                vms.append(name[1].strip())
    return {"containers": containers, "services": services,
            "timers": sorted(set(timers)), "vms": vms}

def step(label, cmd, timeout=120):
    print(f"  {label}…", flush=True)
    rc, out = run(cmd, timeout=timeout)
    print(f"  {label}…{'完成' if rc == 0 else '失败：' + out[:120]}", flush=True)
    return rc == 0

def turn_on():
    if STATE.exists() and not DRY:
        print("独占模式已开启（状态文件存在），先 off 再 on。")
        return 1
    plan = discover()
    total = sum(len(v) for v in plan.values())
    print(f"开启独占模式：将暂停 {total} 项（容器 {len(plan['containers'])}、服务 {len(plan['services'])}、定时器 {len(plan['timers'])}、虚拟机 {len(plan['vms'])}）")
    if not DRY:
        try:
            FLAG.parent.mkdir(parents=True, exist_ok=True)
            FLAG.write_text(str(int(time.time())))
        except OSError as e:
            print(f"  标志文件写入失败（{e}），监控可能误报")
    notify("独占模式已开启", "AI 独占模式暂停监控：NAS 服务已停止给 AI 让资源，期间不判定故障。")
    # 停止顺序与恢复相反：定时器→虚拟机→应用→数据库→存储/网络
    done_timers = [t for t in plan["timers"]
                   if step(f"暂停定时器 {t}", ["systemctl", "stop", t])]
    vm_modes = {}
    for v in plan["vms"]:
        if step(f"保存虚拟机 {v}（managedsave 释放内存）",
                ["virsh", "managedsave", v], timeout=900):
            vm_modes[v] = "managedsave"
        elif step(f"挂起虚拟机 {v}（managedsave 失败，降级 suspend）",
                  ["virsh", "suspend", v]):
            vm_modes[v] = "suspend"
        else:
            print(f"  警告：虚拟机 {v} 未能暂停，仍在运行")
    done_containers = [c for c in reversed(by_restore_order(plan["containers"]))
                       if step(f"停止容器 {c}", ["docker", "stop", "-t", "30", c],
                              timeout=90)]
    stopped = [s for s in reversed(by_restore_order(plan["services"]))
               if step(f"停止服务 {s}", ["systemctl", "stop", s], timeout=300)]
    plan["timers"] = done_timers
    plan["containers"] = done_containers
    plan["container_mode"] = "stop"
    plan["vms"] = list(vm_modes)
    plan["vm_modes"] = vm_modes
    plan["frozen"], plan["stopped"] = [], stopped
    plan["since"] = int(time.time())
    if not DRY:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(plan, ensure_ascii=False, indent=2))
    print("独占模式已开启。SSH/网络/命令行保留。")
    return 0

def turn_off():
    if not STATE.exists():
        if DRY:
            # 无状态文件时按当前运行清单模拟恢复，验证恢复顺序与命令
            found = discover()
            plan = {"containers": found["containers"], "container_mode": "stop",
                    "stopped": found["services"], "frozen": [],
                    "timers": found["timers"], "vms": found["vms"],
                    "vm_modes": {v: "managedsave" for v in found["vms"]}}
            print("[dry-run] 无状态文件，按当前运行清单模拟恢复：")
        else:
            print("独占模式未开启（无状态文件）。")
            return 1
    else:
        plan = json.loads(STATE.read_text(encoding="utf-8"))
    print("关闭独占模式：逐条恢复（存储/网络→数据库→应用→定时器）…")
    # 旧版状态兼容：frozen 服务 thaw、pause 容器 unpause、suspend 虚拟机 resume
    for s in by_restore_order(plan.get("stopped", [])):
        step(f"启动服务 {s}", ["systemctl", "start", s], timeout=300)
    for s in by_restore_order(plan.get("frozen", [])):
        step(f"解冻服务 {s}", ["systemctl", "thaw", s])
    container_cmd = "start" if plan.get("container_mode") == "stop" else "unpause"
    for c in by_restore_order(plan.get("containers", [])):
        step(f"恢复容器 {c}", ["docker", container_cmd, c], timeout=300)
    vm_modes = plan.get("vm_modes", {})
    for v in plan.get("vms", []):
        if vm_modes.get(v, "suspend") == "managedsave":
            step(f"恢复虚拟机 {v}（读回 managedsave）",
                 ["virsh", "start", v], timeout=900)
        else:
            step(f"恢复虚拟机 {v}", ["virsh", "resume", v])
    for t in plan.get("timers", []):
        step(f"恢复定时器 {t}", ["systemctl", "start", t])
    if not DRY:
        FLAG.unlink(missing_ok=True)
        STATE.unlink(missing_ok=True)
    notify("独占模式已关闭", "NAS 服务已全部恢复，已恢复，继续监控。", tags="white_check_mark")
    print("已全部恢复运行。")
    return 0

def status():
    if STATE.exists():
        plan = json.loads(STATE.read_text(encoding="utf-8"))
        print(f"独占模式：开启中（自 {time.strftime('%Y-%m-%d %H:%M', time.localtime(plan.get('since', 0)))}，"
              f"暂停容器 {len(plan.get('containers', []))}、服务 {len(plan.get('frozen', [])) + len(plan.get('stopped', []))}、"
              f"定时器 {len(plan.get('timers', []))}、虚拟机 {len(plan.get('vms', []))}）")
    else:
        print("独占模式：关闭")
    return 0

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    sys.exit({"on": turn_on, "off": turn_off, "status": status}.get(cmd, status)())
