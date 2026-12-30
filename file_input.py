#!/usr/bin/env python3
"""@file references for the text chat and init-image path handling.

Shared by chat.py (all three platforms run the same file) and image_chat.py.
A reference looks like @path, @"path with spaces", @'path', or a drag-and-
drop pasted path with backslash-escaped spaces. File contents are inlined
into the prompt inside a fenced block; overlong files are truncated to the
context budget with an explicit marker instead of failing.
"""
import os
import pathlib
import re

# @"..." | @'...' | @token-with-escaped-spaces
_REF = re.compile(r"""@(?:"([^"]+)"|'([^']+)'|((?:\\ |[^\s"'])+))""")
_BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf",
    ".zip", ".gz", ".xz", ".7z", ".rar", ".exe", ".dll", ".so", ".dylib",
    ".gguf", ".safetensors", ".bin", ".pt", ".pth", ".ckpt", ".mp3",
    ".mp4", ".wav", ".mov", ".db", ".sqlite",
}


def estimate_tokens(text):
    """Rough token estimate: CJK ~1 token/char, other text ~4 chars/token."""
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    return cjk + max(0, (len(text) - cjk)) // 4 + 1


def resolve_path(raw):
    raw = raw.strip().strip('"').strip("'")
    raw = raw.replace("\\ ", " ")
    p = pathlib.Path(os.path.expandvars(raw)).expanduser()
    return p


def _read_text(path):
    data = path.read_bytes()
    if b"\x00" in data[:8192]:
        raise ValueError("binary")
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def expand_file_refs(text, context_tokens=16384, used_tokens=0,
                     reserve_tokens=2048, lang="zh"):
    """Inline @file contents into text. Returns (expanded, notes).

    Budget: context - reserve (answer) - already-used history tokens,
    shared across all referenced files in order. Missing/binary files
    become a note and are left as-is in the prompt.
    """
    notes = []
    refs = list(_REF.finditer(text))
    if not refs:
        return text, notes
    budget = max(256, int(context_tokens) - reserve_tokens - int(used_tokens)
                 - estimate_tokens(text))
    parts = []
    last = 0
    for m in refs:
        raw = m.group(1) or m.group(2) or m.group(3)
        path = resolve_path(raw)
        parts.append(text[last:m.start()])
        last = m.end()
        if path.suffix.lower() in _BINARY_EXTS or not path.is_file():
            reason = ("文件不存在" if lang == "zh" else "not found") \
                if not path.is_file() else \
                ("二进制文件不支持内联" if lang == "zh" else "binary file")
            notes.append("@%s: %s" % (raw, reason))
            parts.append(m.group(0))
            continue
        try:
            content = _read_text(path)
        except (OSError, ValueError) as exc:
            notes.append("@%s: %s" % (raw, exc))
            parts.append(m.group(0))
            continue
        tokens = estimate_tokens(content)
        truncated = False
        if tokens > budget:
            # Keep the head that fits the remaining budget.
            keep = max(0, int(len(content) * budget / max(1, tokens)))
            content = content[:keep]
            truncated = True
            tokens = estimate_tokens(content)
        budget = max(0, budget - tokens)
        marker = ""
        if truncated:
            marker = ("\n[已截断：文件过长，仅内联前部以适配 %d token 上下文]"
                      % context_tokens) if lang == "zh" else \
                     ("\n[truncated to fit %d-token context]" % context_tokens)
            notes.append(("@%s 已截断内联" % raw) if lang == "zh"
                         else ("@%s truncated" % raw))
        else:
            notes.append(("@%s 已内联（约 %d token）" % (raw, tokens))
                         if lang == "zh" else
                         ("@%s inlined (~%d tokens)" % (raw, tokens)))
        parts.append("\n<file path=\"%s\">\n%s%s\n</file>\n"
                     % (path, content, marker))
    parts.append(text[last:])
    return "".join(parts), notes


def parse_init_image(arg):
    """Parse '/init <path> [strength]' argument. Returns (path, strength|None).

    Accepts quoted/drag-pasted paths; a trailing bare number 0..1 is the
    strength. Raises ValueError with a user-facing message on bad input.
    """
    arg = (arg or "").strip()
    if not arg or arg == "-":
        return None, None
    strength = None
    m = re.search(r"\s(0(?:\.\d+)?|1(?:\.0+)?)\s*$", arg)
    if m and not arg.endswith(('"', "'")):
        strength = float(m.group(1))
        arg = arg[:m.start()].strip()
    path = resolve_path(arg)
    if not path.is_file():
        raise ValueError("输入图不存在：" + str(path))
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        raise ValueError("输入图格式不支持（png/jpg/webp/bmp）：" + str(path))
    return path, strength
