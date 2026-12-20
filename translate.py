#!/usr/bin/env python3
"""离线中译英：给图像 prompt 用（SDXL/FLUX 的文本编码器不懂中文）。

方案：llama.cpp llama-cli（ggml CPU 变体自动探测，含 sandybridge，
NAS i5-2400 无 AVX2 可跑）+ Qwen2.5-0.5B-Instruct Q5_K_M（522MB）。
随 SSD 分发，不联网、不依赖系统装包（仅系统 glibc/libstdc++/libssl）。

用法:
  translate.py "中文 prompt"          输出英文译文
  translate.py --negative "不要模糊"  负面提示词翻译
退出码非 0 表示翻译失败，原因在 stderr。
"""
import os
import pathlib
import re
import subprocess
import sys
import portable_runtime as port

ROOT = port.ROOT
LLAMA_CLI = port.translate_binary
MODEL = ROOT / "models" / "translate" / "qwen2.5-0.5b-instruct-q5_k_m.gguf"

CJK_RE = re.compile(r"[一-鿿぀-ヿ가-힯]")

SYSTEM_PROMPT = (
    "Translate the Chinese image prompt into English for an image "
    "generation model. Keep every detail, do not omit or add anything. "
    "Use comma-separated descriptive phrases. "
    "Output only the English translation."
)
SYSTEM_NEGATIVE = (
    "Translate the Chinese text into English. The text lists things to "
    "avoid in an image. Output only comma-separated English phrases "
    "naming those things, for example: blurry, extra fingers, watermark. "
    "No explanation."
)


def has_cjk(text):
    return bool(CJK_RE.search(text or ""))


class TranslateError(Exception):
    pass


def _parse_output(stdout, source):
    """llama-cli stdout 带横幅；译文在 '> 原文' 行之后、'[ Prompt:' 之前。"""
    lines = stdout.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.startswith("> ") and source.strip()[:20] in line:
            start = i + 1
    if start is None:
        raise TranslateError("翻译输出无法解析")
    out = []
    for line in lines[start:]:
        s = line.strip()
        if s.startswith("[ Prompt:") or s.startswith("Exiting"):
            break
        if s:
            out.append(s)
    text = " ".join(out).strip().strip('"').strip()
    if not text:
        raise TranslateError("翻译结果为空")
    if has_cjk(text):
        raise TranslateError("翻译结果仍含中文: " + text[:80])
    if not re.search(r"[A-Za-z]{2,}", text):
        raise TranslateError("翻译结果无英文: " + text[:80])
    return text


def translate(text, negative=False, timeout=240, proc_holder=None):
    """把中文译成英文 prompt。失败抛 TranslateError。

    proc_holder: 可选 list，启动后把 Popen 放进去，供调用方取消。
    """
    text = (text or "").strip()
    if not text:
        raise TranslateError("原文为空")
    cli = LLAMA_CLI()
    if not cli.is_file() or (not port.WINDOWS and not os.access(cli, os.X_OK)):
        raise TranslateError("缺翻译运行时 %s（跑 firstrun 补装）" % cli)
    if not MODEL.is_file():
        raise TranslateError("缺翻译模型 %s（跑 firstrun 补装）" % MODEL)
    from cpu_backend import recommended_threads
    threads = recommended_threads()
    cmd = [str(cli), "-m", str(MODEL),
           "-sys", SYSTEM_NEGATIVE if negative else SYSTEM_PROMPT,
           "-p", text, "-n", "160", "--temp", "0",
           "-st", "--simple-io", "--no-display-prompt",
           "--log-disable", "--no-perf", "--no-warmup",
           "-c", "1024", "-t", str(threads)]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True,
                                cwd=ROOT)
    except OSError as exc:
        raise TranslateError("翻译进程启动失败: %s" % exc)
    if proc_holder is not None:
        proc_holder.append(proc)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise TranslateError("翻译超时（%ds）" % timeout)
    if proc.returncode != 0:
        tail = (stderr or stdout or "").strip().splitlines()
        raise TranslateError("翻译进程退出码 %s: %s"
                             % (proc.returncode, tail[-1][:120] if tail else ""))
    return _parse_output(stdout, text)


def main(argv):
    args = [a for a in argv if a != "--negative"]
    negative = "--negative" in argv
    if not args:
        print("用法: translate.py [--negative] \"中文 prompt\"", file=sys.stderr)
        return 2
    try:
        print(translate(" ".join(args), negative=negative))
    except TranslateError as exc:
        print("翻译失败: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
