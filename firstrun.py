#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""NAS AI first-run 部署程序。

裸 Linux 上第一次打开自动完整部署操作环境，之后快速校验。
python3 标准库，零第三方依赖。中文输出。

用法:
  firstrun.py            完整部署/校验（幂等，可重复运行）
  firstrun.py --check    只读快速校验，不写任何文件
  firstrun.py --dry-run  打印将要执行的动作，不写任何文件
  firstrun.py --download 完整部署时允许自动下载缺失模型（默认只给命令）
  firstrun.py --password-gate   ai 启动密码门（未设置密码直接通过）
  firstrun.py --password-set    设置/修改/清空 ai 启动密码（留空=无密码）
  firstrun.py --password-status 查看启动密码状态
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import local_storage as storage
ROOT = Path(__file__).resolve().parent
CONFIG = storage.path("config")
STATE_FILE = CONFIG / "firstrun-state.json"
PROFILE_FILE = CONFIG / "host-profile.json"
IDENTITY_FILE = CONFIG / "firstrun-identity.json"
MANIFEST_FILE = ROOT / "config/model-manifest.json"
PORTABLE = (ROOT / "config/portable.json").is_file()
PASSWORD_FILE = CONFIG / "password.json"
MEMORY_SETTINGS_FILE = CONFIG / "memory-settings.json"
SWAP_FILE = storage.path("swapfile")
PASSWORD_ITERATIONS = 600000


def refresh_storage_paths():
    """Rebind host-storage globals after firstrun chooses a localai folder."""
    global CONFIG, STATE_FILE, PROFILE_FILE, IDENTITY_FILE, PASSWORD_FILE
    global MEMORY_SETTINGS_FILE, SWAP_FILE
    CONFIG = storage.path("config")
    STATE_FILE = CONFIG / "firstrun-state.json"
    PROFILE_FILE = CONFIG / "host-profile.json"
    IDENTITY_FILE = CONFIG / "firstrun-identity.json"
    PASSWORD_FILE = CONFIG / "password.json"
    MEMORY_SETTINGS_FILE = CONFIG / "memory-settings.json"
    SWAP_FILE = storage.path("swapfile")
REPORT_FILE = ROOT / "REPORT.md"
FSTAB = Path("/etc/fstab")

# 图像模型清单（文本模型清单在 config/model-manifest.json）
IMAGE_MODELS = [
    {"key": "flux1-dev", "path": "models/flux1-dev/flux1-dev-Q5_K_S.gguf",
     "bytes": 8285267232,
     "url": "https://huggingface.co/city96/FLUX.1-dev-gguf/resolve/main/flux1-dev-Q5_K_S.gguf"},
    {"key": "flux1-dev-t5", "path": "models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf",
     "bytes": 3293271232,
     "url": "https://huggingface.co/city96/t5-v1_1-xxl-encoder-gguf/resolve/main/t5-v1_1-xxl-encoder-Q5_K_S.gguf"},
    {"key": "flux1-dev-clip", "path": "models/flux1-dev/clip_l.safetensors",
     "bytes": 246144152,
     "url": "https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/clip_l.safetensors"},
    {"key": "flux1-dev-vae", "path": "models/flux1-dev/ae.safetensors",
     "bytes": 335304388,
     "url": "https://huggingface.co/ffxvs/vae-flux/resolve/main/ae.safetensors",
     "note": "官方 black-forest-labs 仓库 gated，此为镜像源"},
    {"key": "realvisxl-v5", "path": "models/realvisxl-v5/RealVisXL_V5.0_fp16.safetensors",
     "bytes": 6938065488,
     "url": "https://huggingface.co/SG161222/RealVisXL_V5.0/resolve/main/RealVisXL_V5.0_fp16.safetensors"},
    {"key": "realvisxl-lightning", "path": "models/realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors",
     "bytes": 6938065512,
     "url": "https://huggingface.co/SG161222/RealVisXL_V5.0_Lightning/resolve/main/RealVisXL_V5.0_Lightning_fp16.safetensors"},
    {"key": "upscaler-4x-ultrasharp", "path": "models/upscaler/4x-UltraSharp.pth",
     "bytes": 66961958,
     "url": "https://huggingface.co/Kim2091/UltraSharp/resolve/main/4x-UltraSharp.pth"},
    {"key": "translate-qwen2.5-0.5b", "path": "models/translate/qwen2.5-0.5b-instruct-q5_k_m.gguf",
     "bytes": 522186592,
     "url": "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q5_k_m.gguf",
     "note": "中文 prompt 离线译英（图像文本编码器不懂中文）"},
    {"key": "chroma1-hd", "path": "models/chroma1-hd/Chroma1-HD-Q8_0.gguf",
     "bytes": 9735409824,
     "url": "https://huggingface.co/silveroxides/Chroma1-HD-GGUF/resolve/main/Chroma1-HD-Q8_0.gguf"},
    {"key": "lustify-krea2", "path": "models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors",
     "bytes": 14135121080,
     "alternate_bytes": 13148974712,
     "url": "https://huggingface.co/kleitpon/lustify-v10-krea-turbo-int8-convrot/resolve/main/lustify-v10-krea-turbo-int8_convrot.safetensors",
     "note": "本机已验证版本为 14135121080 字节；公开续传源为另一有效 INT8 ConvRot 版本 13148974712 字节"},
    {"key": "lustify-qwen3-vl-q8", "path": "models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf",
     "bytes": 4280406144,
     "url": "https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF/resolve/main/Qwen3VL-4B-Instruct-Q8_0.gguf"},
    {"key": "lustify-wan-vae", "path": "models/lustify/wan_2.1_vae.safetensors",
     "bytes": 253815318,
     "url": "https://huggingface.co/Comfy-Org/Wan-2.1/resolve/main/split_files/vae/wan_2.1_vae.safetensors"},
    {"key": "pixelwave", "path": "models/pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf",
     "bytes": 12701058080,
     "url": "https://huggingface.co/mikeyandfriends/PixelWave_FLUX.1-schnell_04/resolve/main/pixelwave_flux1_schnell_04_Q8_0.gguf"},
    {"key": "bigasp-3", "path": "models/bigasp-3/3fph2juh_flux2klein9b.safetensors",
     "bytes": 18157185168,
     "url": "https://huggingface.co/fancyfeast/bigasp-3/resolve/main/3fph2juh_flux2klein9b.safetensors"},
    {"key": "bigasp-qwen3-q8", "path": "models/bigasp-3/Qwen3-8B-Q8_0.gguf",
     "bytes": 8709519168,
     "url": "https://huggingface.co/unsloth/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-Q8_0.gguf"},
    {"key": "bigasp-flux2-vae", "path": "models/bigasp-3/flux2-vae.safetensors",
     "bytes": 336211292,
     "url": "https://huggingface.co/Comfy-Org/Flux-2-Klein-9B/resolve/main/split_files/vae/flux2-vae.safetensors"},
    {"key": "cyberrealistic-pony", "path": "models/cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors",
     "bytes": 13875718752,
     "url": "https://civitai.com/api/download/models/2884631?fileId=2764485"},
]

# 终端图片预览（chafa 官方静态二进制，随 SSD 分发，不依赖系统装包）
CHAFA = {
    "version": "1.18.3",
    "path": "runtime/chafa/chafa",
    "bytes": 7183456,
    "sha256": "7a979cb0fc976c52d92b3b9f09b153d198532b2a4dd822796ce6447d976ecb8b",
    "url": "https://hpjansson.org/chafa/releases/static/chafa-1.18.3-1-x86_64-linux-gnu.tar.gz",
    "archive_member": "chafa-1.18.3-1-x86_64-linux-gnu/chafa",
    "note": "官方静态链接包，glibc >= 2.17（2013 年后发行版）可用；CPU 指令集自动探测",
}

# 离线翻译运行时（llama.cpp，随 SSD 分发；ggml CPU 变体自动探测，
# 含 sandybridge，NAS i5-2400 无 AVX2 可跑；需系统 libssl3/libstdc++）
LLAMA = {
    "version": "b13393",
    "path": "runtime/llama/llama-cli",
    "url": "https://github.com/ggml-org/llama.cpp/releases/download/b13393/llama-b13393-bin-ubuntu-x64.tar.gz",
    "note": "llama.cpp 官方预编译包，ggml 变体自动探测（含 sandybridge）",
}

REQUIRED_DIRS = ["models", "config", "runtime"]
WRITABLE_DIRS = []  # models/runtime 只读即可
REQUIRED_TOOLS = ["python3", "findmnt", "blkid", "flock", "curl"]
BINARIES = [
    "runtime/bmoe-cli-v0.56.0-linux-x86_64/bmoe-server",
    "runtime/sd-cpp/sd-cli",
    "runtime/chafa/chafa",
    "runtime/llama/llama-cli",
    "exclusive.py",
]


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def run(cmd, timeout=15):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as exc:
        return 1, str(exc)


def generation_running():
    """检测 sd-cli / image_chat 是否在跑（生成中不碰 images 权限）。"""
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "sd-cli" in cmd or "image_chat.py" in cmd:
            if int(entry.name) != os.getpid():
                return True
    return False


def write_atomic(path, text):
    """原子写入；目录属 root 无写权限时经 sudo 落盘。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".firstrun-tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    # sudo 兜底
    try:
        p = subprocess.run(["sudo", "-n", "tee", str(path)],
                           input=text, capture_output=True, text=True, timeout=30)
        return p.returncode == 0
    except Exception:
        return False


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


class Context:
    def __init__(self, mode, download):
        self.mode = mode            # full / check / dry-run
        self.download = download
        self.readonly = mode in ("check", "dry-run", "menu")
        self.steps = []
        self.identity = {}
        self.profile = {}

    def log(self, msg):
        print(msg, flush=True)

    def plan(self, msg):
        if self.mode == "dry-run":
            self.log("  [dry-run] 将执行: " + msg)

    def record(self, step, status, detail):
        self.steps.append({"step": step, "status": status,
                           "detail": detail, "time": now()})
        mark = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}[status]
        self.log(f"[{mark}] {step}: {detail}")
        if not self.readonly:
            self.save_state()

    def save_state(self):
        state = {"updated": now(), "root": str(ROOT), "steps": self.steps,
                 "all_ok": all(s["status"] != "fail" for s in self.steps)}
        write_atomic(STATE_FILE, json.dumps(state, ensure_ascii=False, indent=2) + "\n")


# ---------- ai 启动密码 ----------
def load_password_config():
    """None=从未设置; dict=已设置（含 enabled=False 留空无密码）; corrupt 标记解析失败。"""
    if not PASSWORD_FILE.is_file():
        return None
    cfg = read_json(PASSWORD_FILE)
    if not isinstance(cfg, dict) or "enabled" not in cfg:
        return {"corrupt": True}
    return cfg


def password_status():
    cfg = load_password_config()
    if cfg is None:
        return "unconfigured"
    if cfg.get("corrupt"):
        return "corrupt"
    return "enabled" if cfg.get("enabled") else "disabled"


def verify_password(password, cfg):
    try:
        salt = base64.b64decode(cfg["salt"])
        expected = base64.b64decode(cfg["hash"])
        iterations = int(cfg.get("iterations", PASSWORD_ITERATIONS))
    except Exception:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def write_password_config(password):
    """password 为空字符串=无密码。只存 pbkdf2 哈希+盐，文件权限 600。"""
    if password:
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                      salt, PASSWORD_ITERATIONS)
        cfg = {"enabled": True, "algo": "pbkdf2_hmac_sha256",
               "iterations": PASSWORD_ITERATIONS,
               "salt": base64.b64encode(salt).decode(),
               "hash": base64.b64encode(digest).decode(),
               "updated": now()}
    else:
        cfg = {"enabled": False, "updated": now()}
    if not write_atomic(PASSWORD_FILE, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"):
        return False
    try:
        os.chmod(PASSWORD_FILE, 0o600)
    except OSError:
        run(["sudo", "-n", "chmod", "600", str(PASSWORD_FILE)])
    return True


def prompt_new_password(first=False):
    """返回新密码（空字符串=无密码）；EOF/Ctrl-C 抛异常由调用方处理。"""
    label = ("设置 ai 启动密码（留空=无密码）: " if first
             else "输入新密码（留空=取消密码）: ")
    while True:
        password = getpass.getpass(label)
        if not password:
            return ""
        if getpass.getpass("再次输入确认: ") == password:
            return password
        print("两次输入不一致，请重试。")


def set_password_interactive(first=False):
    cfg = load_password_config()
    try:
        if cfg and cfg.get("enabled"):
            for attempt in range(3):
                old = getpass.getpass("请输入当前密码: ")
                if verify_password(old, cfg):
                    break
                print(f"密码错误，请重试（剩余 {2 - attempt} 次）。")
            else:
                print("密码错误次数过多，未修改。", file=sys.stderr)
                return 1
        password = prompt_new_password(first=first)
    except (EOFError, KeyboardInterrupt):
        print("\n已取消，未修改密码。", file=sys.stderr)
        return 1
    if not write_password_config(password):
        print("密码配置写入失败。", file=sys.stderr)
        return 1
    print("已设置 ai 启动密码。" if password else "ai 启动密码已清空（无密码）。")
    return 0


def password_gate():
    cfg = load_password_config()
    if cfg is None or not cfg.get("enabled"):
        if cfg and cfg.get("corrupt"):
            print("密码配置损坏，无法验证。请运行 firstrun.py --password-set 重设。",
                  file=sys.stderr)
            return 1
        return 0
    for attempt in range(3):
        try:
            password = getpass.getpass("请输入 ai 启动密码: ")
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。", file=sys.stderr)
            return 1
        if verify_password(password, cfg):
            return 0
        print(f"密码错误，请重试（剩余 {2 - attempt} 次）。")
    print("密码错误次数过多，已退出。", file=sys.stderr)
    return 1


def step_password(ctx):
    """启动密码设置步骤；任何状态都不让 --check 失败。"""
    status = password_status()
    if ctx.readonly:
        detail = {"unconfigured": "尚未设置（完整 firstrun 时询问，留空=无密码）",
                  "enabled": "已设置启动密码",
                  "disabled": "未设置密码（留空）",
                  "corrupt": "密码配置损坏，请运行 firstrun.py --password-set 重设"}[status]
        ctx.record("启动密码", "warn" if status == "corrupt" else "ok", detail)
        return True
    if not sys.stdin.isatty():
        ctx.record("启动密码", "ok", f"非交互运行，跳过密码设置（状态 {status}）")
        return True
    if status == "unconfigured":
        ctx.log("设置 ai 启动密码（输入不回显）:")
        rc = set_password_interactive(first=True)
        ctx.record("启动密码", "ok" if rc == 0 else "warn",
                   "已完成首次密码设置" if rc == 0 else "首次密码设置已取消，下次再询问")
        return True
    detail = {"enabled": "已设置启动密码", "disabled": "未设置密码（留空）",
              "corrupt": "密码配置损坏"}[status]
    try:
        answer = input(f"启动密码: {detail}。是否修改？[y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer in ("y", "yes"):
        rc = set_password_interactive()
        ctx.record("启动密码", "ok" if rc == 0 else "warn",
                   "密码已修改" if rc == 0 else "密码修改未完成")
    else:
        ctx.record("启动密码", "warn" if status == "corrupt" else "ok", detail)
    return True


# ---------- 步骤 1: 分区识别 ----------
def mount_info_for(path):
    """从 /proc/mounts 找 path 所在挂载的设备与挂载点（最长前缀匹配）。"""
    best = None
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    target = str(path)
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        dev, mnt, fstype = parts[0], parts[1].replace("\\040", " "), parts[2]
        if target == mnt or target.startswith(mnt.rstrip("/") + "/"):
            if best is None or len(mnt) > len(best[1]):
                best = (dev, mnt, fstype)
    return best


def blkid_export(dev):
    info = {}
    if shutil.which("blkid"):
        rc, out = run(["blkid", "-o", "export", dev])
        if rc != 0:
            rc, out = run(["sudo", "-n", "blkid", "-o", "export", dev])
        for line in out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                info[k.strip()] = v.strip()
    return info


def by_label(label):
    link = Path("/dev/disk/by-label") / label
    try:
        if link.exists():
            return str(link.resolve())
    except OSError:
        pass
    return None


def step_partitions(ctx):
    if PORTABLE:
        ctx.identity = {"ai_mount": str(ROOT), "portable": True}
        ctx.record("分区识别", "ok", f"便携程序目录 {ROOT}（任意 U 盘/磁盘，无 UUID/fstab 要求）")
        return True
    info = mount_info_for(ROOT)
    if not info:
        ctx.record("分区识别", "fail", f"无法确定 {ROOT} 的挂载信息")
        return False
    dev, mnt, fstype = info
    blk = blkid_export(dev)
    uuid = blk.get("UUID", "")
    label = blk.get("LABEL", "")
    # blkid 无权限时用 by-label/by-uuid 链接反查
    if not uuid:
        by_uuid = Path("/dev/disk/by-uuid")
        if by_uuid.is_dir():
            for link in by_uuid.iterdir():
                try:
                    if str(link.resolve()) == dev:
                        uuid = link.name
                        break
                except OSError:
                    continue
    if not label and by_label("ai") == dev:
        label = "ai"
    data_dev = by_label("data")
    data_uuid = ""
    if data_dev:
        data_uuid = blkid_export(data_dev).get("UUID", "")
        if not data_uuid:
            by_uuid = Path("/dev/disk/by-uuid")
            if by_uuid.is_dir():
                for link in by_uuid.iterdir():
                    try:
                        if str(link.resolve()) == data_dev:
                            data_uuid = link.name
                            break
                    except OSError:
                        continue
    ctx.identity = {"ai_device": dev, "ai_mount": mnt, "ai_fstype": fstype,
                    "ai_uuid": uuid, "ai_label": label,
                    "data_device": data_dev or "", "data_uuid": data_uuid}
    recorded = read_json(IDENTITY_FILE) or {}
    detail = f"AI 分区 {dev} 挂载 {mnt} ({fstype}) label={label or '?'} UUID={uuid or '未知'}"
    if data_dev:
        detail += f"；DATA {data_dev} UUID={data_uuid or '未知'}"
    else:
        detail += "；未发现 label=data 分区"
    if recorded.get("ai_uuid") and uuid and recorded["ai_uuid"] != uuid:
        # UUID 不符: 进入初始化写新配置, 不硬退出
        detail += f"；UUID 与已记录 {recorded['ai_uuid']} 不符，按新盘初始化"
        ctx.record("分区识别", "warn", detail)
    elif not uuid:
        ctx.record("分区识别", "warn", detail + "；UUID 未能读取，fstab 持久化将跳过")
    else:
        ctx.record("分区识别", "ok", detail)
    if not ctx.readonly:
        write_atomic(IDENTITY_FILE,
                     json.dumps(ctx.identity, ensure_ascii=False, indent=2) + "\n")
    else:
        ctx.plan(f"写入 {IDENTITY_FILE}")
    return bool(uuid)


# ---------- 步骤 2: 硬件探测 ----------
def step_hardware(ctx):
    from cpu_backend import detect, probe
    mem_kb = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                mem_kb = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    mem_gb = round(mem_kb / 1024 / 1024, 1)
    info = detect()
    model = info["cpu_model"]
    flags = set(info["cpu_flags_intersection"])
    threads = info["cpu_threads_recommended"]
    cores = info["cpu_cores_visible"]
    variant = info["ggml_cpu_variant_expected"]
    virt = ""
    if shutil.which("systemd-detect-virt"):
        rc, out = run(["systemd-detect-virt"], timeout=5)
        virt = out.strip().splitlines()[0] if out.strip() else ""
    try:
        usage = shutil.disk_usage(ROOT)
        free_gb = round(usage.free / 1024**3, 1)
        total_gb = round(usage.total / 1024**3, 1)
    except OSError:
        free_gb = total_gb = 0
    # 本机配置档: NAS 16GB 规格由探测得出, 不写死; 脚本默认不被改动
    if mem_gb >= 14:
        tier = "nas-16gb"
        expert_cache_gb = min(10, max(4, int(mem_gb) - 6))
        image_default = "1024x1024"
        sd_params = "--params-backend disk --mmap --vae-segmented"
    elif mem_gb >= 8:
        tier = "mid-8gb"
        expert_cache_gb = 4
        image_default = "1024x1024"
        sd_params = "--params-backend disk --mmap --vae-segmented"
    else:
        tier = "below-spec"
        expert_cache_gb = 1
        image_default = "1024x1024 (NAS 16GB 默认；本机内存低于规格)"
        sd_params = "--params-backend disk --mmap --vae-segmented"
    ctx.profile = {
        "generated": now(), "hostname": platform.node(),
        "mem_gb": mem_gb, "cpu_model": model, "cpu_cores": cores,
        "cpu_threads_recommended": threads,
        "cpu_flags_key": [k for k, value in info["cpu_flags_key"].items() if value],
        "cpu_features": info["cpu_flags_key"], "cpu_thread_source": info["cpu_thread_source"],
        "ggml_cpu_variant": variant, "cpu_flag_source": "Linux process affinity intersection",
        "text_threads": "BigMoe --auto", "image_threads": threads,
        "virtualization": virt or "unknown",
        "disk_total_gb": total_gb, "disk_free_gb": free_gb,
        "spec_tier": tier, "expert_cache_gb_suggest": expert_cache_gb,
        "sd_cli_params_suggest": sd_params, "image_default_suggest": image_default,
        "sd_cli_type_by_family": {"SDXL fp16": "q8_0", "Pony FP32": "native f32",
                                  "FLUX GGUF": "native GGUF", "Krea2 ConvRot": "native INT8"},
    }
    detail = (f"内存 {mem_gb}GB，CPU {model or '未知'} {cores} 逻辑核，图像线程 {threads}，文本自动，"
              f"ggml 预计基础档 {variant}，磁盘可用 {free_gb}/{total_gb}GB，"
              f"虚拟化 {virt or '未知'}，规格档 {tier}，专家缓存建议 {expert_cache_gb}GB")
    if "avx2" not in flags:
        detail += f"；当前环境未提供 AVX2"
    status = "ok" if tier != "below-spec" else "warn"
    if tier == "below-spec":
        detail += "；内存低于 NAS 16GB 规格，默认设置不降配，生成可能内存不足"
    ctx.record("硬件探测", status, detail)
    old_profile = read_json(PROFILE_FILE) or {}
    keys = ("hostname", "cpu_model", "cpu_cores", "cpu_features", "cpu_threads_recommended",
            "cpu_thread_source", "mem_gb", "virtualization")
    changed = (not isinstance(old_profile, dict) or not old_profile.get("ggml_probes")
               or any(old_profile.get(k) != ctx.profile.get(k) for k in keys))
    if not ctx.readonly or (ctx.mode == "menu" and changed):
        ctx.profile["ggml_probes"] = probe()
        ctx.profile["ggml_cpu_variant_selected"] = {
            name: result.get("preferred") for name, result in ctx.profile["ggml_probes"].items()
        }
        rc, out = run([str(ROOT/CHAFA["path"]), "--version"], timeout=6)
        ctx.profile["chafa_applying"] = next((ln.split(":",1)[1].strip().split()
            for ln in out.splitlines() if ln.startswith("Applying:")), []) if rc == 0 else []
        write_atomic(PROFILE_FILE,
                     json.dumps(ctx.profile, ensure_ascii=False, indent=2) + "\n")
    else:
        ctx.plan(f"写入 {PROFILE_FILE}")
    return True


# ---------- 步骤 3: 依赖自检 ----------
def step_dependencies(ctx):
    problems = []
    notes = []
    notes.append(f"python3 {platform.python_version()}")
    for tool in REQUIRED_TOOLS:
        if not shutil.which(tool):
            problems.append(f"缺工具 {tool}")
    variant = ctx.profile.get("ggml_cpu_variant", "")
    for rel in BINARIES:
        path = ROOT / rel
        if not path.is_file():
            problems.append(f"缺二进制 {rel}")
            continue
        if not os.access(path, os.X_OK):
            problems.append(f"不可执行 {rel}")
            if not ctx.readonly:
                run(["sudo", "-n", "chmod", "+x", str(path)])
        if shutil.which("ldd"):
            rc, out = run(["ldd", str(path)])
            missing = [ln.strip() for ln in out.splitlines() if "not found" in ln]
            if missing:
                problems.append(f"{rel} 缺动态库: {'; '.join(missing)}")
    sd_path = ROOT / "runtime/sd-cpp/sd-cli"
    if sd_path.is_file() and os.access(sd_path, os.X_OK):
        rc, help_text = run([str(sd_path), "--help"], timeout=20)
        # sd-cli-required-options: keep in sync across firstrun* + tools/runtime_check.py
        required_options = ("--backend", "--params-backend", "--max-ram", "--max-vram",
                            "--threads", "--batched-cfg", "--attn-type",
                            "--vae-segmented", "--vae-scratch-dir",
                            "--vae-workspace-mb", "--checkpoint-dir",
                            "--resume-from", "--disable-prefetch",
                            "--mmap", "--no-mmap", "--diffusion-model",
                            "--t5xxl", "--clip_l", "--llm", "--vae",
                            "--cfg-scale", "--sampling-method", "--scheduler",
                            "--flow-shift", "--clip-skip", "--extra-sample-args",
                            "--linear-type", "--init-img", "--strength",
                            "--steps", "--seed")
        missing_options = [opt for opt in required_options if opt not in help_text]
        if rc or missing_options:
            problems.append("sd-cli 参数不完整: " + ",".join(missing_options or [str(rc)]))
        else:
            notes.append("sd-cli 已识别五模型所需 CLI 参数")
    # chafa 终端图片预览：版本校验，缺失时给命令，--download 可补
    chafa_path = ROOT / CHAFA["path"]
    if chafa_path.is_file() and os.access(chafa_path, os.X_OK):
        rc, out = run([str(chafa_path), "--version"], timeout=10)
        first = out.splitlines()[0].strip() if out.splitlines() else ""
        if rc == 0 and CHAFA["version"] in first:
            applying = next((ln.partition(":")[2].strip() for ln in out.splitlines()
                             if ln.startswith("Applying:")), "未知")
            notes.append(f"chafa {CHAFA['version']} 已启用 {applying}")
        else:
            problems.append(f"chafa 版本异常: {first or rc}")
    else:
        cmd = (f"mkdir -p '{chafa_path.parent}' && curl -L '{CHAFA['url']}' | "
               f"tar -xz -C '{chafa_path.parent}' --strip-components=1 && chmod +x '{chafa_path}'")
        if ctx.download and not ctx.readonly:
            ctx.log("  下载 chafa ...")
            chafa_path.parent.mkdir(parents=True, exist_ok=True)
            rc, out = run(["bash", "-c", cmd], timeout=600)
            if rc == 0 and chafa_path.is_file():
                notes.append(f"chafa {CHAFA['version']} 下载完成")
            else:
                problems.append("chafa 下载失败，手动命令: " + cmd)
        else:
            problems.append("缺 chafa（终端图片预览），补装命令: " + cmd)
    # llama-cli 离线翻译运行时：版本校验，缺失时给命令，--download 可补
    llama_path = ROOT / LLAMA["path"]
    if llama_path.is_file() and os.access(llama_path, os.X_OK):
        rc, out = run([str(llama_path), "--version"], timeout=10)
        if rc == 0 and "13393" in out:
            notes.append(f"llama-cli {LLAMA['version']} 就绪（离线译英，{LLAMA['note']}）")
        else:
            problems.append(f"llama-cli 版本异常: {(out.splitlines() or [rc])[0]}")
    else:
        cmd = (f"mkdir -p '{llama_path.parent}' && curl -L '{LLAMA['url']}' | "
               f"tar -xz -C '{llama_path.parent}' --strip-components=1 && chmod +x '{llama_path}'")
        if ctx.download and not ctx.readonly:
            ctx.log("  下载 llama.cpp ...")
            llama_path.parent.mkdir(parents=True, exist_ok=True)
            rc, out = run(["bash", "-c", cmd], timeout=600)
            if rc == 0 and llama_path.is_file():
                notes.append(f"llama-cli {LLAMA['version']} 下载完成")
            else:
                problems.append("llama.cpp 下载失败，手动命令: " + cmd)
        else:
            problems.append("缺 llama-cli（离线译英），补装命令: " + cmd)
    # ggml CPU 变体库存在性
    for runtime in ("runtime/sd-cpp", "runtime/bmoe-cli-v0.56.0-linux-x86_64",
                    "runtime/llama"):
        probe_result = ctx.profile.get("ggml_probes", {}).get(Path(runtime).name, {})
        if probe_result.get("preferred"):
            notes.append(f"{runtime} 本机评分首选 {probe_result['preferred']}")
            continue
        lib = ROOT / runtime / f"libggml-cpu-{variant}.so"
        if variant and not lib.is_file():
            fallback = ROOT / runtime / "libggml-cpu-x64.so"
            if fallback.is_file():
                notes.append(f"{runtime} 无 {variant} 变体，备有 x64")
            else:
                problems.append(f"{runtime} 无可用 ggml CPU 变体")
        elif variant:
            notes.append(f"{runtime} 基础档 {variant} 文件存在")
    if problems:
        ctx.record("依赖自检", "fail", "；".join(problems + notes))
        return False
    ctx.record("依赖自检", "ok", "；".join(notes))
    return True


# ---------- 步骤 4: 目录与权限 ----------
def step_dirs(ctx):
    generating = generation_running()
    problems = []
    notes = []
    for name in REQUIRED_DIRS:
        path = ROOT / name
        if not path.is_dir():
            if ctx.readonly:
                problems.append(f"缺目录 {name}")
                ctx.plan(f"创建目录 {path}")
            else:
                try:
                    path.mkdir(parents=True, exist_ok=True)
                    notes.append(f"已创建 {name}")
                except OSError:
                    rc, _ = run(["sudo", "-n", "mkdir", "-p", str(path)])
                    if rc == 0:
                        run(["sudo", "-n", "chmod", "777", str(path)])
                        notes.append(f"已创建 {name} (sudo)")
                    else:
                        problems.append(f"无法创建目录 {name}")
            continue
        if name in WRITABLE_DIRS and not os.access(path, os.W_OK):
            if name == "images" and generating:
                notes.append("images 生成进行中，跳过权限改动")
            elif ctx.readonly:
                problems.append(f"目录不可写 {name}")
                ctx.plan(f"修复 {path} 写权限")
            else:
                rc, _ = run(["sudo", "-n", "chmod", "777", str(path)])
                if rc == 0 and os.access(path, os.W_OK):
                    notes.append(f"已修复 {name} 写权限")
                else:
                    problems.append(f"目录不可写 {name}")
    if generating:
        notes.append("检测到生成进行中")
    if ctx.readonly:
        if not storage.writable(): problems.append("主机 localai 不可写")
    else:
        try: storage.ensure()
        except OSError as exc: problems.append(f"主机 localai 不可写: {exc}")
    notes.append(f"主机存储 {storage.storage_dir()}")
    if problems:
        ctx.record("目录权限", "fail", "；".join(problems + notes))
        return False
    ctx.record("目录权限", "ok", "；".join(notes) if notes else "目录齐全且可写")
    return True


# ---------- 步骤 5: fstab 持久化 ----------
def step_fstab(ctx):
    if PORTABLE:
        ctx.record("挂载持久化", "ok", "便携版跳过 fstab")
        return True
    uuid = ctx.identity.get("ai_uuid", "")
    data_uuid = ctx.identity.get("data_uuid", "")
    if not uuid:
        ctx.record("挂载持久化", "warn", "AI 分区 UUID 未知，跳过 fstab（不写设备名）")
        return True
    desired = [(uuid, os.environ.get("AI_MOUNT", "/mnt/ai"))]
    if data_uuid:
        desired.append((data_uuid, "/mnt/data"))
    try:
        current = FSTAB.read_text(encoding="utf-8", errors="replace")
    except OSError:
        current = ""
    lines = current.splitlines()
    actions = []
    new_lines = list(lines)
    for u, mnt in desired:
        want = f"UUID={u} {mnt} ext4 defaults,nofail 0 2"
        if any(ln.strip() == want for ln in lines):
            continue
        # 同挂载点的旧设备名行: 替换为 UUID 行, 不重复添加
        replaced = False
        for i, ln in enumerate(new_lines):
            parts = ln.split()
            if len(parts) >= 2 and parts[1] == mnt and not ln.strip().startswith("#"):
                if parts[0] != f"UUID={u}":
                    actions.append(f"替换 {mnt} 的设备名行 -> {want}")
                    new_lines[i] = want
                replaced = True
                break
        if not replaced:
            actions.append(f"追加 {want}")
            new_lines.append(want)
    if not actions:
        ctx.record("挂载持久化", "ok", "fstab 已有 UUID 行，无需改动")
        return True
    if ctx.readonly:
        for a in actions:
            ctx.plan(f"fstab: {a}（写前备份，不重新挂载）")
        ctx.record("挂载持久化", "warn", "fstab 待更新: " + "；".join(actions))
        return True
    backup = f"/etc/fstab.firstrun-bak-{time.strftime('%Y%m%d%H%M%S')}"
    rc, _ = run(["sudo", "-n", "cp", "-a", str(FSTAB), backup])
    if rc != 0:
        ctx.record("挂载持久化", "fail", "fstab 备份失败，未改动")
        return False
    text = "\n".join(new_lines) + "\n"
    p = subprocess.run(["sudo", "-n", "tee", str(FSTAB)], input=text,
                       capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        ctx.record("挂载持久化", "fail", f"fstab 写入失败（备份 {backup}）")
        return False
    ctx.record("挂载持久化", "ok",
               "；".join(actions) + f"；备份 {backup}；未重新挂载，重启后生效")
    return True


# ---------- 步骤 6: 模型完整性 ----------
def model_entries():
    import model_admin as admin
    if PORTABLE:
        reg = read_json(ROOT / "config/custom-models.json")
        out = []
        for e in (reg if isinstance(reg, list) else []):
            if not isinstance(e, dict):
                continue
            # deploy-model.py records "size" (not "bytes") and, for
            # multi-file models, a files[] list covering every component.
            files = e.get("files") if isinstance(e.get("files"), list) else None
            if files:
                for item in files:
                    if isinstance(item, dict) and item.get("path"):
                        rel = item["path"]
                        p = Path(rel)
                        if (not p.is_absolute() and not (ROOT / p).exists()
                                and p.parts[:1] != ("models",) and e.get("model_dir")):
                            rel = str(Path(e["model_dir"]) / p)
                        out.append({"key": e.get("id", "?"), "path": rel,
                                    "bytes": item.get("size", 0), "url": ""})
            elif e.get("path"):
                out.append({"key": e.get("id", "?"), "path": e["path"],
                            "bytes": e.get("size", e.get("bytes", 0)), "url": e.get("url", "")})
        return out
    entries = []
    manifest = read_json(MANIFEST_FILE)
    if isinstance(manifest, list):
        for item in manifest:
            for f in item.get("files", []):
                url = (f"https://huggingface.co/{item.get('repo','')}/resolve/"
                       f"{item.get('revision','main')}/{f.get('path','')}")
                entries.append({"key": item.get("key", "?"),
                                "path": f"models/{item.get('key','')}/{f.get('path','')}",
                                "bytes": f.get("bytes", 0), "url": url})
    entries.extend(IMAGE_MODELS)
    return [e for e in entries if admin.required_path(e['path'])]


def step_models(ctx):
    problems = []
    notes = []
    for e in model_entries():
        path = ROOT / e["path"]
        allowed_sizes = {e["bytes"], e.get("alternate_bytes", e["bytes"])}
        # bytes==0 means "size not recorded" (custom model): existence is
        # all that can be checked, not a demand for a zero-byte file.
        if path.is_file() and (not e["bytes"] or path.stat().st_size in allowed_sizes):
            continue
        if path.is_file():
            problems.append(f"{e['key']} 大小不符 {path.stat().st_size} 不在 {sorted(allowed_sizes)}")
        else:
            problems.append(f"{e['key']} 缺失")
        download_bytes = e.get("alternate_bytes", e["bytes"])
        if e.get("url"):
            cmd = (f"sudo mkdir -p '{path.parent}' && sudo curl -fC - -L '{e['url']}' "
                   f"-o '{path}.part' && test $(sudo stat -c %s '{path}.part') -eq {download_bytes} "
                   f"&& sudo mv '{path}.part' '{path}'")
            notes.append(f"{e['key']} 续传命令: {cmd}" + (f"（{e['note']}）" if e.get("note") else ""))
        else:
            notes.append(f"{e['key']} 无下载地址：用菜单 D 以相同显示名重新部署即可续传/补齐")
        if e.get("url") and ctx.download and not ctx.readonly:
            ctx.log(f"  下载 {e['key']} ...")
            rc, out = run(["sudo", "-n", "mkdir", "-p", str(path.parent)])
            if rc == 0:
                rc, out = run(["sudo", "-n", "curl", "-f", "-C", "-", "-L",
                               e["url"], "-o", str(path) + ".part"], timeout=86400)
            part = Path(str(path) + ".part")
            if rc == 0 and part.is_file() and part.stat().st_size == download_bytes:
                rc, out = run(["sudo", "-n", "mv", str(part), str(path)])
                if rc == 0 and path.stat().st_size in allowed_sizes:
                    problems.pop()
                    notes.append(f"{e['key']} 下载完成")
            if rc != 0:
                notes.append(f"{e['key']} 下载失败：{out[-300:]}")
    if problems:
        for n in notes:
            ctx.log("  " + n)
        ctx.record("模型完整性", "fail", "；".join(problems))
        return False
    ctx.record("模型完整性", "ok",
                   f"{len(model_entries())} 个已部署模型文件齐全（0 个有效，用菜单 D 部署）" if PORTABLE
                   else f"{len(model_entries())} 个模型文件齐全且大小正确")
    return True


# ---------- 步骤 7: 验证门 ----------
def step_verified(ctx, all_ok):
    if PORTABLE:
        ctx.record("验证门", "ok" if all_ok else "warn", "便携版无 DEPLOYMENT_VERIFIED 门；无模型也可进菜单")
        return all_ok
    verified = False
    try:
        verified = any(ln.strip() == "DEPLOYMENT_VERIFIED"
                       for ln in REPORT_FILE.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        pass
    if all_ok and not verified:
        if ctx.readonly:
            ctx.plan(f"向 {REPORT_FILE} 追加 DEPLOYMENT_VERIFIED")
            ctx.record("验证门", "warn", "全部校验通过，待写入 DEPLOYMENT_VERIFIED")
            return True
        try:
            text = REPORT_FILE.read_text(encoding="utf-8", errors="replace") \
                if REPORT_FILE.is_file() else "# NAS AI 部署报告\n"
        except OSError:
            text = "# NAS AI 部署报告\n"
        if write_atomic(REPORT_FILE, text.rstrip("\n") + "\nDEPLOYMENT_VERIFIED\n"):
            ctx.record("验证门", "ok", "已写入 DEPLOYMENT_VERIFIED，菜单解锁")
            return True
        ctx.record("验证门", "fail", "DEPLOYMENT_VERIFIED 写入失败")
        return False
    if verified:
        ctx.record("验证门", "ok" if all_ok else "warn",
                   "DEPLOYMENT_VERIFIED 已存在" + ("" if all_ok else "，但本次校验有失败项"))
    else:
        ctx.record("验证门", "fail", "校验未全部通过，未置 DEPLOYMENT_VERIFIED")
    return all_ok


def memory_settings():
    data = read_json(MEMORY_SETTINGS_FILE) if 'read_json' in globals() else None
    if not isinstance(data, dict): data = {}
    return {"auto_swap": bool(data.get("auto_swap", True)), "mmap": bool(data.get("mmap", True))}
def save_memory_settings(data):
    CONFIG.mkdir(parents=True, exist_ok=True)
    tmp = MEMORY_SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(MEMORY_SETTINGS_FILE)
def ram_gb():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"): return int(line.split()[1]) / 1048576
    except Exception: pass
    return 16.0
def recommended_swap_gb():
    ram = ram_gb()
    return 48 if ram <= 8.5 else 32 if ram <= 16.5 else 16 if ram <= 32.5 else 8
def toggle_memory(key):
    data = memory_settings(); data[key] = not data[key]; save_memory_settings(data)
    print(f"{key}={'ON' if data[key] else 'OFF'}")
    if key == "auto_swap" and data[key]: return ensure_swap()
    return 0
def ensure_swap():
    if not memory_settings()["auto_swap"]:
        print("auto_swap=OFF"); return 0
    size_gb = recommended_swap_gb()
    print(f"RAM={ram_gb():.1f}GB recommended_swap={size_gb}GB swapfile={SWAP_FILE}")
    try:
        active = Path("/proc/swaps").read_text()
    except Exception: active = ""
    if str(SWAP_FILE) in active:
        print("swap already active"); return 0
    if os.geteuid() != 0:
        print("Need root/sudo to create/enable swapfile; run: sudo python3 firstrun.py --ensure-swap"); return 0
    free = shutil.disk_usage(ROOT).free
    if free < (size_gb + 10) * 1024**3:
        print("Not enough free space for swapfile"); return 1
    if not SWAP_FILE.exists() or SWAP_FILE.stat().st_size != size_gb * 1024**3:
        subprocess.run(["fallocate", "-l", f"{size_gb}G", str(SWAP_FILE)], check=True)
        os.chmod(SWAP_FILE, 0o600)
        subprocess.run(["mkswap", str(SWAP_FILE)], check=True)
    subprocess.run(["swapon", str(SWAP_FILE)], check=False)
    try:
        fstab = FSTAB.read_text() if FSTAB.exists() else ""
        line = f"{SWAP_FILE} none swap sw 0 0"
        if line not in fstab:
            with FSTAB.open("a") as f: f.write(line + "\n")
    except Exception as e: print(f"fstab update failed: {e}")
    print("swap enabled"); return 0


def install_desktop_entry():
    """Install ~/.local/share/applications/vagabrain-linux-x86-64.desktop (Linux).

    Icon points at ROOT/icon.png (absolute, resolved at install time);
    Exec keeps using the ai command entry. Both coexist.
    """
    apps = Path.home() / ".local" / "share" / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    entry = apps / "vagabrain-linux-x86-64.desktop"
    text = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Vagabrain AI Menu (Linux x86-64)\n"
        "Comment=Portable local AI menu\n"
        f"Exec={ROOT / 'ai'}\n"
        f"Icon={ROOT / 'icon.png'}\n"
        "Terminal=true\n"
        "Categories=Utility;\n")
    entry.write_text(text, encoding="utf-8")
    entry.chmod(0o755)
    print("desktop entry installed:", entry)
    return 0


def compiler_local_copy():
    """Resident compiler: copy small model to host localai (SHA-verified)."""
    try:
        import instruction_compiler as compiler
        if compiler.model_available():
            path = compiler.effective_model_path()
            print(" [compiler] local copy:", path)
    except Exception as e:
        print(" [compiler] local copy skipped:", e)

def main():
    ap = argparse.ArgumentParser(description="NAS AI first-run 部署程序")
    ap.add_argument("--check", action="store_true", help="只读快速校验")
    ap.add_argument("--dry-run", action="store_true", help="打印将执行的动作，不写入")
    ap.add_argument("--download-deps", action="store_true", help="download missing runtime deps only (chafa/llama/swap tools), not models")
    ap.add_argument("--download", action="store_true", help="允许自动下载缺失模型")
    ap.add_argument("--password-gate", action="store_true", help="ai 启动密码门")
    ap.add_argument("--password-set", action="store_true", help="设置/修改/清空启动密码")
    ap.add_argument("--password-status", action="store_true", help="查看启动密码状态")
    ap.add_argument("--first", action="store_true", help="首次设置密码（配合 --password-set）")
    ap.add_argument("--toggle-swap", action="store_true")
    ap.add_argument("--toggle-mmap", action="store_true")
    ap.add_argument("--ensure-swap", action="store_true")
    ap.add_argument("--memory-status", action="store_true")
    ap.add_argument("--menu-check", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--install-desktop", action="store_true", help="安装 Linux .desktop 入口（图标 icon.png，Exec 仍为 ai）")
    ap.add_argument("--storage-parent")
    ap.add_argument("--storage-dir")
    ap.add_argument("--show-storage", action="store_true")
    args = ap.parse_args()
    if args.install_desktop:
        return install_desktop_entry()
    if args.show_storage:
        print(storage.storage_dir()); return 0
    if args.storage_parent or args.storage_dir:
        print("Host storage:", storage.configure(args.storage_parent, args.storage_dir))
    if not any((args.check, args.dry_run, args.menu_check, args.password_gate, args.password_set, args.password_status, args.toggle_swap, args.toggle_mmap, args.ensure_swap, args.memory_status, args.storage_parent, args.storage_dir)) and sys.stdin.isatty():
        # Existing default localai first: wait for y/n before any install UI.
        answer = storage.prompt_existing_default()
        if answer == "use":
            refresh_storage_paths()
            print("Resolved storage:", storage.storage_dir())
        elif answer == "new":
            storage.choose_new_storage()
            refresh_storage_paths()
        else:
            print("Default storage:", storage.resolve_storage())
            print("Current storage:", storage.storage_dir())
            change = input("Change storage location? [y/N] ").strip().lower() in ("y", "yes")
            if change:
                entered = input("Parent folder (localai will be created): ").strip()
                if entered: print("Resolved storage:", storage.configure(parent=entered))
            else: print("Resolved storage:", storage.configure())
            refresh_storage_paths()
    if (args.storage_parent or args.storage_dir) and not any((args.check,args.dry_run,args.menu_check,args.download,args.download_deps)):
        return 0
    if args.toggle_swap: return toggle_memory("auto_swap")
    if args.toggle_mmap: return toggle_memory("mmap")
    if args.ensure_swap: return ensure_swap()
    if args.memory_status:
        d=memory_settings(); print(f"auto_swap={'ON' if d['auto_swap'] else 'OFF'} mmap={'ON' if d['mmap'] else 'OFF'} ram={ram_gb():.1f}GB recommended_swap={recommended_swap_gb()}GB"); return 0
    if args.password_gate:
        return password_gate()
    if args.password_set:
        return set_password_interactive(first=args.first)
    if args.password_status:
        print(password_status())
        return 0
    mode = "check" if args.check else ("dry-run" if args.dry_run else "full")
    if args.menu_check and mode == "full":
        mode = "menu"
    ctx = Context(mode, args.download or args.download_deps)
    ctx.download_models = args.download
    ctx.download_deps = args.download_deps
    ctx.log(f"NAS AI first-run（模式 {mode}）ROOT={ROOT}")
    results = []
    results.append(step_partitions(ctx))
    results.append(step_hardware(ctx))
    results.append(step_dependencies(ctx))
    results.append(step_dirs(ctx))
    results.append(step_fstab(ctx))
    results.append(step_models(ctx))
    results.append(step_password(ctx))
    if mode == "full":
        try: ensure_swap()
        except Exception as e: ctx.log(f"swap setup failed: {e}")
    compiler_local_copy()
    all_ok = all(results)
    ok = step_verified(ctx, all_ok)
    if not ctx.readonly:
        ctx.save_state()
    ctx.log("first-run 完成: " + ("全部通过" if ok and all_ok else "存在失败/警告项，见上"))
    return 0 if (ok and all_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
