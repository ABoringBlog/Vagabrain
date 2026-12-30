#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Prompt-only skills for the local text chat.

A skill is one markdown file with frontmatter:

    ---
    name: translate
    description: Translate text faithfully
    keywords: 翻译, translate, 译成
    ---
    Instruction body injected into the system prompt.

Default skills ship in <program root>/skills/ (SSD program area, read-only).
User skills live in <localai>/skills/ and win on name collision. Enable /
disable state persists in <localai>/config/skills-settings.json. No tool
execution: a skill only shapes the system prompt.
"""
import json
import os
import re
import sys
from pathlib import Path

import ui_text

ROOT = Path(os.environ.get("AI_ROOT") or Path(__file__).resolve().parent).resolve()
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def localai_dir():
    try:
        import local_storage as storage
        return storage.storage_dir()
    except Exception:
        return Path(os.environ.get("LOCALAI_HOME") or Path.home() / "localai")


def default_skills_dir():
    return ROOT / "skills"


def user_skills_dir():
    return localai_dir() / "skills"


def settings_path():
    return localai_dir() / "config" / "skills-settings.json"


def parse_skill(text, source):
    """Parse one skill file. Returns dict or None when malformed."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    meta = {}
    i = 1
    while i < len(lines) and lines[i].strip() != "---":
        key, sep, val = lines[i].partition(":")
        if sep:
            meta[key.strip().lower()] = val.strip()
        i += 1
    if i >= len(lines):
        return None
    name = meta.get("name", "").strip()
    body = "\n".join(lines[i + 1:]).strip()
    if not NAME_RE.match(name) or not body:
        return None
    keywords = [k.strip() for k in re.split(r"[,，、]", meta.get("keywords", "")) if k.strip()]
    models = [m.strip().lower() for m in re.split(r"[,，、/ ]+", meta.get("models", "")) if m.strip()]
    types = [t.strip().lower() for t in re.split(r"[,，、/ ]+", meta.get("types", "text")) if t.strip()]
    types = [t for t in types if t in ("text", "image", "video")] or ["text"]
    params = {}
    for key in ("negative", "camera"):
        if meta.get(key):
            params[key] = meta[key]
    for key, cast in (("steps", int), ("width", int), ("height", int),
                      ("fps", int), ("cfg", float), ("duration_s", float),
                      ("strength", float)):
        if meta.get(key):
            try:
                params[key] = cast(meta[key])
            except ValueError:
                pass
    return dict(name=name, description=meta.get("description", "").strip(),
                keywords=keywords, types=types, models=models, params=params,
                body=body, source=source)


def _load_dir(directory, source):
    found = {}
    try:
        files = sorted(Path(directory).glob("*.md"))
    except OSError:
        return found
    for f in files:
        try:
            skill = parse_skill(f.read_text(encoding="utf-8"), source)
        except OSError:
            skill = None
        if skill:
            skill["path"] = str(f)
            found[skill["name"]] = skill
    return found


def load_skills():
    """All skills; user skills override defaults on name collision."""
    skills = _load_dir(default_skills_dir(), "default")
    skills.update(_load_dir(user_skills_dir(), "user"))
    return skills


def load_disabled():
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
        return set(data.get("disabled") or [])
    except (OSError, ValueError, AttributeError):
        return set()


def save_disabled(disabled):
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"disabled": sorted(disabled)}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, path)


def enabled_skills():
    disabled = load_disabled()
    return {n: s for n, s in load_skills().items() if n not in disabled}


def applies_to_model(skill, model):
    """Empty models list = all models; otherwise tier/profile/alias match."""
    models = skill.get("models") or []
    if not models or not model:
        return True
    key = str(model).strip().lower()
    if key.startswith("custom:"):
        key = key[7:]
    return key in models or any(m in key or key in m for m in models)


def for_model(skills, model):
    return {n: s for n, s in skills.items() if applies_to_model(s, model)}


def create_skill(name, description, keywords, types, models, body):
    """Persist a custom skill under <localai>/skills; returns its path."""
    if not NAME_RE.match(name or ""):
        raise ValueError("invalid skill name")
    if not (body or "").strip():
        raise ValueError("empty skill body")
    types = [t for t in (types or ["text"]) if t in ("text", "image", "video")] or ["text"]
    lines = ["---", "name: " + name,
             "description: " + (description or "").strip(),
             "keywords: " + ", ".join(keywords or []),
             "types: " + ", ".join(types)]
    if models:
        lines.append("models: " + ", ".join(m.strip().lower() for m in models if m.strip()))
    lines += ["---", body.strip(), ""]
    directory = user_skills_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name + ".md")
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)
    return path


def match_skills(prompt, skills=None, target=None, model=None):
    """Keyword auto-match: enabled skills whose keyword appears in prompt."""
    if skills is None:
        skills = enabled_skills()
    if target:
        skills = {n: s for n, s in skills.items()
                  if target in s.get("types", ["text"])}
    if model:
        skills = for_model(skills, model)
    low = prompt.lower()
    hits = []
    for name in sorted(skills):
        for kw in skills[name]["keywords"]:
            if kw and kw.lower() in low:
                hits.append(skills[name])
                break
    return hits


def compose_system(skills):
    """System-prompt block for the given skill dicts (empty when none)."""
    if not skills:
        return ""
    parts = ["Active skills (follow these instructions for this reply):"]
    for s in skills:
        parts.append("## Skill: %s\n%s" % (s["name"], s["body"]))
    return "\n\n".join(parts)


def resolve(prompt, explicit=None, target=None, model=None):
    """Skills for one message: explicit /name wins, else keyword match."""
    skills = enabled_skills()
    if explicit:
        skill = skills.get(explicit)
        if skill and (not target or target in skill.get("types", ["text"])) \
                and applies_to_model(skill, model):
            return [skill]
        return []
    return match_skills(prompt, skills, target=target, model=model)


# ---------------------------------------------------------------- CLI / menu
def _label(skill, disabled, lang):
    state = ("禁用" if lang == "zh" else "OFF") if skill["name"] in disabled \
        else ("启用" if lang == "zh" else "ON")
    src = ("用户" if lang == "zh" else "user") if skill["source"] == "user" \
        else ("默认" if lang == "zh" else "default")
    models = ",".join(skill.get("models") or []) or "all"
    return "%s [%s|%s|%s|%s] %s" % (skill["name"], state, src, "/".join(skill.get("types", ["text"])), models, skill["description"])


def print_list(lang="zh"):
    skills = load_skills()
    disabled = load_disabled()
    if not skills:
        print("没有 skills。" if lang == "zh" else "No skills found.")
        return 0
    for name in sorted(skills):
        ui_text.print_wrapped(_label(skills[name], disabled, lang), subsequent_indent="  ")
    return 0


def interactive(lang="zh"):
    zh = lang == "zh"
    while True:
        skills = load_skills()
        disabled = load_disabled()
        names = sorted(skills)
        print("\n" + ("Skills 管理（纯提示词，无工具执行）" if zh else "Skills (prompt-only, no tool execution)"))
        ui_text.print_wrapped(("默认 skills: %s\n用户 skills: %s（同名优先）" if zh else
               "Default skills: %s\nUser skills: %s (wins on name clash)")
              % (default_skills_dir(), user_skills_dir()),
              subsequent_indent="  ")
        if not names:
            print("没有 skills。" if zh else "No skills found.")
            return 0
        for i, name in enumerate(names, 1):
            ui_text.print_wrapped("%d  %s" % (i, _label(skills[name], disabled, lang)), subsequent_indent="    ")
        print(("输入编号切换启用/禁用，v编号 查看，a 添加自定义 Skill，q 返回：" if zh
               else "Number toggles on/off, v<number> views, a add custom skill, q back: "), end="", flush=True)
        try:
            choice = input().strip()
        except EOFError:
            return 0
        if choice.lower() in ("q", ""):
            return 0
        if choice.lower() == "a":
            try:
                name = input("名称 name: " if zh else "Name: ").strip()
                desc = input("描述 description: " if zh else "Description: ").strip()
                kw = input("触发词 keywords（逗号分隔）: " if zh else "Keywords (comma separated): ")
                tp = input("类型 types text/image/video（默认 image）: " if zh else "Types text/image/video (default image): ")
                md = input("适用模型 models（逗号分隔，空=全部，如 lustify, pony）: " if zh
                           else "Models (comma separated, empty=all, e.g. lustify, pony): ")
                print("正文 body（单独一行 . 结束）:" if zh else "Body (single . line ends):")
                body_lines = []
                while True:
                    line = input()
                    if line.strip() == ".":
                        break
                    body_lines.append(line)
                path = create_skill(
                    name, desc,
                    [k.strip() for k in re.split(r"[,，、]", kw) if k.strip()],
                    [t.strip().lower() for t in re.split(r"[,，、/ ]+", tp) if t.strip()] or ["image"],
                    [m.strip() for m in re.split(r"[,，、/ ]+", md) if m.strip()],
                    "\n".join(body_lines))
                print(("已添加：" if zh else "Added: ") + str(path))
            except (EOFError, ValueError) as exc:
                print(("添加失败：" if zh else "Add failed: ") + str(exc))
            continue
        view = choice.lower().startswith("v")
        num = choice[1:] if view else choice
        if not num.isdigit() or not 1 <= int(num) <= len(names):
            print("无效输入。" if zh else "Invalid choice.")
            continue
        name = names[int(num) - 1]
        if view:
            s = skills[name]
            print("\n--- %s ---\n%s\n%s\n%s" % (name, s["description"],
                  ("触发词：" if zh else "Keywords: ") + ", ".join(s["keywords"]), s["body"]))
            input("Enter...")
        else:
            disabled.symmetric_difference_update({name})
            save_disabled(disabled)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    lang = "en" if "--lang" in argv and argv[argv.index("--lang") + 1] == "en" else "zh"
    if "--list" in argv:
        return print_list(lang)
    if "--show" in argv:
        name = argv[argv.index("--show") + 1]
        skill = load_skills().get(name)
        if not skill:
            print("No such skill: " + name)
            return 1
        print(compose_system([skill]))
        return 0
    if "--toggle" in argv:
        name = argv[argv.index("--toggle") + 1]
        if name not in load_skills():
            print("No such skill: " + name)
            return 1
        disabled = load_disabled()
        disabled.symmetric_difference_update({name})
        save_disabled(disabled)
        print(name, "OFF" if name in disabled else "ON")
        return 0
    if "--match" in argv:
        prompt = argv[argv.index("--match") + 1]
        print(",".join(s["name"] for s in match_skills(prompt)))
        return 0
    return interactive(lang)


if __name__ == "__main__":
    sys.exit(main())
