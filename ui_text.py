#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Display-width aware terminal text helpers shared by all three platforms.

Menus and dialogs must never silently cut text off: long lines wrap by
terminal display width (CJK = 2 columns, combining marks = 0), English
words break at spaces when possible, and only a single token longer than
the whole line is hard-split.  Ellipsis clipping exists only for places
where one physical line is a hard constraint (progress counters, popup
labels), and there it is visible rather than silent.
"""
import os
import re
import shutil
import unicodedata

MENU_MAX_INNER = 72


def char_width(c):
    if unicodedata.combining(c):
        return 0
    return 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1


def text_width(s):
    return sum(char_width(c) for c in str(s))


def terminal_columns(default=80):
    try:
        cols = int(os.environ.get("COLUMNS") or 0)
        if cols > 0:
            return cols
    except ValueError:
        pass
    try:
        return shutil.get_terminal_size((default, 24)).columns
    except Exception:
        return default


def menu_inner_width(columns=None):
    """Box inner width: full 72 on wide terminals, shrinks to fit narrow
    ones so the border itself never wraps and breaks the frame."""
    cols = terminal_columns() if columns is None else columns
    return max(24, min(MENU_MAX_INNER, cols - 4))


def _is_cjk(c):
    return unicodedata.east_asian_width(c) in ("W", "F")


def _tokens(line):
    """Split into wrappable tokens: spaces stay attached to the word
    before them, each CJK char is its own token, other runs stay whole."""
    tokens = []
    buf = ""
    for c in line:
        if c == " ":
            buf += c
            tokens.append(buf)
            buf = ""
        elif _is_cjk(c):
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(c)
        else:
            buf += c
    if buf:
        tokens.append(buf)
    return tokens


def _hard_split(token, width):
    parts, buf, used = [], "", 0
    for c in token:
        w = char_width(c)
        if buf and used + w > width:
            parts.append(buf)
            buf, used = "", 0
        buf += c
        used += w
    if buf:
        parts.append(buf)
    return parts


def wrap_text(text, width, indent="", subsequent_indent=None):
    """Wrap text to display width; returns a list of lines (no trailing
    spaces).  Explicit newlines are preserved."""
    width = max(8, int(width))
    if subsequent_indent is None:
        subsequent_indent = indent
    out = []
    for raw in str(text).replace("\r", "").split("\n"):
        line_indent = indent if not out else subsequent_indent
        avail = max(8, width - text_width(line_indent))
        cur, used = "", 0
        for token in _tokens(raw):
            tw = text_width(token)
            if cur and used + tw > avail:
                out.append(line_indent + cur.rstrip())
                line_indent = subsequent_indent
                avail = max(8, width - text_width(line_indent))
                cur, used = "", 0
                token = token.lstrip(" ")
                tw = text_width(token)
                if not token:
                    continue
            if tw > avail:  # single token longer than the line
                if cur:
                    out.append(line_indent + cur.rstrip())
                    line_indent = subsequent_indent
                    avail = max(8, width - text_width(line_indent))
                    cur, used = "", 0
                pieces = _hard_split(token, avail)
                for piece in pieces[:-1]:
                    out.append(line_indent + piece.rstrip())
                    line_indent = subsequent_indent
                    avail = max(8, width - text_width(line_indent))
                cur = pieces[-1] if pieces else ""
                used = text_width(cur)
            else:
                cur += token
                used += tw
        out.append(line_indent + cur.rstrip())
    return out


def clip_ellipsis(s, width):
    """One-line clip with a visible ellipsis (never silent truncation)."""
    s = str(s).replace("\n", " ").replace("\r", " ")
    if text_width(s) <= width:
        return s
    out, used = "", 0
    for c in s:
        w = char_width(c)
        if used + w > max(0, width - 1):
            break
        out += c
        used += w
    return out + "…"


def pad(s, width):
    s = str(s)
    return s + " " * max(0, width - text_width(s))


def fit_segments(parts, width, sep=" | "):
    """Join header segments, dropping trailing optional ones until the
    line fits; the first segment (model name) is never dropped."""
    parts = [str(p) for p in parts if str(p)]
    while len(parts) > 1 and text_width(sep.join(parts)) > width:
        parts.pop()
    return sep.join(parts)


def message_lines(message, width, max_lines=3):
    """Status-line text wrapped to at most max_lines display lines.
    Full text also lives in the transcript, so nothing is lost."""
    lines = wrap_text(message, max(8, width - 2))
    return lines[:max_lines] if lines else [""]


_MARKER = re.compile(r"^([> ]{2})(\S+ {2})?")


def continuation_indent(text):
    """Hanging indent aligning wrapped menu rows under their label,
    e.g. '> D  Deploy...' wraps under 'Deploy', not under the marker."""
    m = _MARKER.match(str(text))
    if not m:
        return ""
    return " " * text_width(m.group(0))


def box_lines(text, inner_width):
    """Menu box content lines: wrapped, hanging indent, padded."""
    return [pad(line, inner_width)
            for line in wrap_text(text, inner_width,
                                  subsequent_indent=continuation_indent(text))]


def print_wrapped(text, indent="", subsequent_indent=None, file=None):
    """Print text wrapped to the terminal width (never truncated)."""
    for line in wrap_text(text, max(20, terminal_columns() - 1),
                          indent=indent,
                          subsequent_indent=subsequent_indent):
        print(line, file=file)
