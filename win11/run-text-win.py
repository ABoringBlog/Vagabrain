#!/usr/bin/env python3
"""Windows text launcher: self-built llama-server.exe, mmap default ON.

Menu text 1-3 -> fast/balanced/max. mmap switch (config/win-settings.json,
default ON) maps to llama.cpp --load-mode mmap; OFF -> --load-mode none.
This llama.cpp build has no --mmap/--moe-stream/--cache-mb flags.
"""
import os, subprocess, sys
from pathlib import Path
from importlib import util as _u
_spec=_u.spec_from_file_location("frw", str(Path(__file__).resolve().parent.parent/"firstrun-win.py"))
frw=_u.module_from_spec(_spec); _spec.loader.exec_module(frw)
ROOT=frw.ROOT
MODELS={"fast":"models/qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf","balanced":"models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf","max":"models/qwen35-397b/Qwen3.5-397B-A17B-Opus-4.6-Reasoning-Uncensored-Q3_K_M.gguf"}
def main(argv):
    tier=argv[1] if len(argv)>1 else "fast"
    if tier not in MODELS: print("Usage: run-text-win.py fast|balanced|max"); return 2
    cfg=frw.load_settings()
    ram,commit,rec=frw.pagefile_info()
    eng=frw.find_text_engine()
    dry=bool(os.environ.get("TEXT_DRY_RUN"))
    if eng and not dry:
        eng=frw.stage_exe(eng)
    exe=str(eng or ROOT/"runtime/llama-win/llama-server.exe")
    load_mode="mmap" if cfg["mmap"] else "none"
    args=[exe,"-m",str(ROOT/MODELS[tier]),"--ctx-size","16384","--host","127.0.0.1","--port","8765","--load-mode",load_mode]
    print("engine=%s mmap=%s (load-mode=%s) auto_swap=%s RAM=%.1fGB commit=%.1fGB recommended_pagefile=%dGB" % (exe,cfg["mmap"],load_mode,cfg["auto_swap"],ram or 0,commit or 0,rec))
    print("CMD:",subprocess.list2cmdline(args))
    print("Open http://127.0.0.1:8765 after the model loads. Ctrl+C stops the server.")
    if dry: return 0
    if not eng: print("FAILED: Windows text engine missing (runtime/llama-win/llama-server.exe or AI_TEXT_ENGINE)"); return 1
    if not (ROOT/MODELS[tier]).is_file(): print("FAILED: model missing:",ROOT/MODELS[tier]); return 1
    return subprocess.call(args, cwd=str(Path(exe).parent))
if __name__=="__main__": sys.exit(main(sys.argv))
