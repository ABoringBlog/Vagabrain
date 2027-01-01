#!/usr/bin/env python3
"""macOS menu using the same model rows and original dialogs as Windows/Linux."""
import importlib.util
import json
import os
from pathlib import Path
import platform
import select
import subprocess
import sys

ROOT = Path(os.environ.get("AI_ROOT") or Path(__file__).resolve().parent.parent).resolve()
sys.path.insert(0, str(ROOT))
import portable_runtime as port
import local_storage as storage

spec = importlib.util.spec_from_file_location("ai_win_menu", str(ROOT / "ai-win.py"))
menu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(menu)
FIRST = ROOT / "mac/firstrun-mac.py"


def run(*args, env=None):
    return subprocess.call([sys.executable, "-B"] + [str(a) for a in args], env=env)


def key():
    import termios, tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
        if ch == "\x1b" and select.select([sys.stdin], [], [], .1)[0]:
            seq = sys.stdin.read(1)
            if seq == "[" and select.select([sys.stdin], [], [], .1)[0]:
                return {"A": "up", "B": "down"}.get(sys.stdin.read(1), "esc")
            return "esc"
        if ch == "1" and select.select([sys.stdin], [], [], .4)[0]:
            nxt = sys.stdin.read(1)
            if nxt.isdigit():
                return "num" + ch + nxt
        return "enter" if ch in ("\r", "\n") else ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def act(sel):
    if sel == 1000:
        return menu.admin.interactive(menu.lang())
    if sel == 1001:
        import instruction_compiler
        instruction_compiler.interactive(menu.lang())
        return 0
    if sel == 1002:
        import desktop_agent
        desktop_agent.interactive(menu.lang())
        return 0
    if sel == 26:
        import skills as skillmod
        skillmod.interactive(menu.lang())
        return 0
    if sel >= 27:
        rows = menu.custom_rows()
        if sel - 27 >= len(rows):
            return 2
        ident, kind, name, state = rows[sel - 27][:4]
        if state != "READY":
            print("Model unavailable:", name)
            input("Enter...")
            return 1
        if kind == "text":
            return run(ROOT / "chat.py", "custom:" + ident)
        if kind == "image":
            return run(ROOT / "image_chat.py", "custom:" + ident)
        if kind == "upscale":
            return run(ROOT / "upscale_chat.py", env=dict(os.environ, AI_CUSTOM_UPSCALE_ID=ident))
        if kind == "video":
            return run(ROOT / "deploy-model.py", "--launch", ident)
        return 2
    if sel == 23: return storage.interactive("import", menu.lang())
    if sel == 24: return storage.interactive("export", menu.lang())
    if sel == 21:
        return run(ROOT / "deploy-model.py", "--lang", menu.lang())
    if menu.PORTABLE and sel < 12:
        return 2
    if sel < 12 and not menu.admin.visible(menu.builtin_key(sel)):
        return 2
    if sel < 12:
        state = menu.builtin_state(menu.builtin_key(sel))
        if state not in ("READY", "UNVERIFIED"):
            print("Model is not installed or incomplete:", state)
            input("Enter...")
            return 1
    if sel < 3:
        return run(ROOT / "chat.py", menu.TEXT[sel][2])
    if sel < 11:
        return run(ROOT / "image_chat.py", menu.IMG[sel - 3][2])
    if sel == 11:
        return run(ROOT / "upscale_chat.py")
    if sel == 12:
        print("Exclusive mode affects NAS services on Linux. On macOS close heavy apps manually.")
        input("Enter...")
        return 0
    if sel == 17:
        port.save_setting("auto_swap", not port.settings()["auto_swap"])
        run(FIRST, "--swap-status")
        input("Enter...")
        return 0
    if sel == 18:
        port.save_setting("mmap", not port.settings()["mmap"])
        return 0
    if sel == 25:
        menu.memory_cap.interactive_choose(menu.lang())
        input("Enter...")
        return 0
    if sel == 13:
        print("No inference is running from the menu." if menu.PORTABLE else "Stop dialogs, then unmount the AI volume in OmniMount when ready.")
        input("Enter...")
        return 0
    if sel == 19:
        run(FIRST, "--wizard")
        input("Enter...")
        return 0
    if sel == 20:
        menu.save_lang("en" if menu.lang() == "zh" else "zh")
        return 0
    if sel == 16:
        return run(FIRST, "--password-set")
    return 0


def main():
    if "--verify-models" in sys.argv:
        return menu.verify_models()
    if "--preview" in sys.argv:
        menu.render(menu.model_entries()[0][0] if menu.model_entries() else 21)
        return 0
    if "--dry-run-launch" in sys.argv:
        return menu.main()
    if (storage.path("config/password.json")).exists() and run(FIRST, "--password-gate") != 0:
        return 1
    marker = storage.path("config/mac-setup.json")
    try:
        done = platform.node() in json.loads(marker.read_text(encoding="utf-8")).get("hosts", [])
    except (OSError, ValueError):
        done = False
    if not done:
        run(FIRST, "--wizard")
    order = [e[0] for e in menu.model_entries()] + [21] + ([1000] if (menu.custom_rows() or not menu.PORTABLE) else []) + [12, 17, 18, 25, 26, 1001, 1002, 13, 19, 20, 16, 23, 24, 15]
    pos = 0
    while True:
        order = [e[0] for e in menu.model_entries()] + [21] + ([1000] if (menu.custom_rows() or not menu.PORTABLE) else []) + [12, 17, 18, 25, 26, 1001, 1002, 13, 19, 20, 16, 23, 24, 15]
        pos = min(pos, len(order) - 1)
        menu.render(order[pos])
        pressed = key()
        if pressed == "up": pos = (pos - 1) % len(order)
        elif pressed == "down": pos = (pos + 1) % len(order)
        elif pressed.lower() == "q": return 0
        elif pressed.lower() in "dresmgkcapflix" and len(pressed) == 1:
            act({"d": 21, "r": 1000, "e": 12, "s": 17, "m": 18, "g": 25, "k": 26, "c": 1001, "a": 1002, "p": 16, "f": 19, "l": 20, "i": 23, "x": 24}[pressed.lower()])
        elif pressed == "enter":
            if order[pos] == 15: return 0
            act(order[pos])
        elif pressed.startswith("num") or pressed.isdigit():
            n = int(pressed[3:] if pressed.startswith("num") else pressed)
            ents = menu.model_entries()
            if 1 <= n <= len(ents): act(ents[n - 1][0])


if __name__ == "__main__":
    sys.exit(main())


