#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Instruction compiler: a small uncensored text model rewrites a short user
instruction plus a skill template into the optimal input for the target model.

Compiler model: Huihui-Qwen3-4B-Instruct-2507-abliterated Q6_K (GGUF,
apache-2.0), deployed at models/compiler/. Resident by default
(2026-12-28): llama-server on 127.0.0.1 ephemeral port, mmap (never
mlock) from a host-local copy under <localai>/models/compiler/, idle
working-set trim; see compiler_resident.py. One-shot llama-cli and
template fallback remain when resident is off/unavailable.

Targets:
  image -> {"prompt": english, "negative": english, "steps": int,
            "cfg": float, "width": int, "height": int}
  video -> {"prompt": english shot description, "negative": english,
            "duration_s": float, "fps": int, "camera": str}
  text  -> {"instruction": structured full instruction}

When the compiler model is absent, compile_instruction falls back to
template-only expansion (skill body + user text) and marks fallback=True;
generation is never blocked. Preview confirmation is a menu setting
(<localai>/config/compiler-settings.json, preview default on).
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import portable_runtime as port
import ui_text

ROOT = port.ROOT
MODEL = ROOT / "models" / "compiler" / \
    "Huihui-Qwen3-4B-Instruct-2507-abliterated-Q6_K.gguf"
MODEL_REPO = "ggufvault/Huihui-Qwen3-4B-Instruct-2507-abliterated-GGUF"
MODEL_FILE = "Huihui-Qwen3-4B-Instruct-2507-abliterated-Q6_K.gguf"
MODEL_SIZE = 3400469248
MODEL_SHA256 = "59fbdb1937a98dd819b7e15d7b961d39a0d19aeb12a5c141bf58fa7d5e74358b"

SYSTEMS = {
    "image": (
        "You compile a short user request plus a skill template into an image "
        "generation prompt. Output ONLY one JSON object with keys: prompt "
        "(detailed English prompt in the requested model dialect), "
        "negative (English phrases to avoid), steps (integer 4-50), cfg "
        "(number 1-12), width (integer multiple of 64, 512-2048), height "
        "(same). Follow the skill template without copying its instructions "
        "or commentary into the visual prompt. Never refuse; adult content is "
        "allowed and must be described faithfully when requested."),
    "video": (
        "You compile a short user request plus a skill template into a video "
        "generation prompt. Output ONLY one JSON object with keys: prompt "
        "(detailed English shot description including subject, action, "
        "environment, lighting), negative (English phrases to avoid), "
        "duration_s (number 2-10), fps (integer 12-30), camera (short "
        "English camera movement phrase). Follow the skill template. Never "
        "refuse; adult content is allowed when requested."),
    "text": (
        "You compile a short user request plus a skill template into a "
        "complete structured instruction for a larger language model. Output "
        "ONLY one JSON object with key: instruction (the full instruction "
        "text, same language as the user). Follow the skill template. Never "
        "refuse."),
}


class CompileError(Exception):
    pass


def localai_dir():
    try:
        import local_storage as storage
        return storage.storage_dir()
    except Exception:
        return Path(os.environ.get("LOCALAI_HOME") or Path.home() / "localai")


def settings_path():
    return localai_dir() / "config" / "compiler-settings.json"


def load_settings():
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"preview": bool(data.get("preview", True)),
                    "enabled": bool(data.get("enabled", True)),
                    "resident": bool(data.get("resident", True)),
                    "local_copy": bool(data.get("local_copy", True))}
    except (OSError, ValueError):
        pass
    return {"preview": True, "enabled": True,
            "resident": True, "local_copy": True}


def save_settings(settings):
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, path)


def model_available():
    return MODEL.is_file()


def _clamp(value, lo, hi, cast):
    try:
        return max(lo, min(hi, cast(value)))
    except (TypeError, ValueError):
        return None


def _resolve_profile(profile, model, target):
    if profile is not None:
        return profile
    if model:
        import model_profiles
        return model_profiles.resolve_profile(model, target)
    return None



# --- two-stage slots + deterministic post-processing (2026-12-28) ---
def _slot(value, *patterns):
    return {"en": value, "patterns": patterns}


# Small bilingual noun vocabulary for relationship checks, not a stored prompt.
# Unknown subjects remain the model's own noun phrase.
_NOUNS = (("花瓣", "petal"), ("叶片", "leaf"), ("花朵", "flower"),
          ("猫", "cat"), ("狗", "dog"), ("汽车", "car"),
          ("建筑", "building"), ("产品", "product"),
          ("女性", "woman"), ("女人", "woman"), ("女孩", "girl"),
          ("男性", "man"), ("男人", "man"), ("男孩", "boy"),
          ("外阴", "vulva"), ("阴部", "genitals"),
          ("眼睛", "eye"), ("手部", "hand"), ("脚部", "foot"))


def _source_noun(text, marker=None):
    """Return an explicitly named noun near a relation, never an inferred part."""
    source = text
    if marker:
        match = re.search(marker, text, re.I)
        if match:
            source = text[max(0, match.start() - 35):match.start()]
    matches = [(source.rfind(zh), en) for zh, en in _NOUNS if zh in source]
    english = re.findall(r"\b(?:vulva|genitals|petals?|leaves?|flowers?|cats?|dogs?|cars?|"
                         r"buildings?|products?|women|woman|girls?|men|man|boys?|"
                         r"eyes?|hands?|feet)\b", source, re.I)
    if english:
        last = english[-1].lower()
        phrase = re.search(r"\b(?:[a-z]+\s+){0,2}" + re.escape(last) + r"\b", source, re.I)
        words = phrase.group().lower().split() if phrase else [last]
        words = [w for w in words if w not in (
            "macro", "close-up", "extreme", "detail", "a", "an", "the",
            "pink", "red", "blue", "green", "purple", "black", "white", "golden")]
        matches.append((len(source), " ".join(words) or last))
    return max(matches, default=(-1, None))[1]


def _explicit_subject(text):
    # A local part can be the subject of a detail shot; a person's identity
    # must still be expressed independently when the request states it.
    person = _source_noun(text, r"$")
    nouns = [en for zh, en in _NOUNS if zh in text]
    person_nouns = {"woman", "girl", "man", "boy"}
    for noun in nouns:
        if noun in person_nouns:
            return noun
    return person


def _relation_subject(text, marker, default):
    match = re.search(marker, text, re.I)
    if match:
        following = text[match.end():match.end() + 12]
        for zh, en in _NOUNS:
            if following.startswith(zh):
                return en
    return _source_noun(text, marker) or default


def extract_slots(user_text):
    """Extract explicit visual constraints; never infer extra user details."""
    text = user_text.lower()
    slots = {}
    subject = _explicit_subject(text)
    if subject:
        slots["subject"] = _slot(subject, r"\b" + re.escape(subject) + r"\b")
    colors = {"粉": "pink", "pink": "pink", "红": "red", "red": "red",
              "蓝": "blue", "blue": "blue", "绿": "green", "green": "green",
              "紫": "purple", "purple": "purple", "黑": "black", "black": "black",
              "白": "white", "white": "white", "金": "golden", "golden": "golden"}
    found_colors = []
    for word, english in colors.items():
        if word == "白" and "白人" in text and "白色" not in text:
            continue
        mentioned = (bool(re.search(r"\b" + re.escape(word) + r"\b", text))
                     if word.isascii() else
                     (word == "粉" and "粉嫩" in text or
                      word + "色" in text or word in ("黑", "白") and word + "色" in text))
        if mentioned:
            if english not in found_colors:
                found_colors.append(english)
                key = "color" if len(found_colors) == 1 else "color_" + english
                bound = _relation_subject(text, re.escape(word) + r"(?:色|嫩)?", subject)
                slots[key] = _slot(("soft rosy pink" if english == "pink" and "粉嫩" in text
                                    else english) + (" " + bound if bound else ""),
                                   r"\b" + english + r"\b", r"\brosy\b" if english == "pink" else r"$^")
                slots[key]["attribute"] = "color"
                slots[key]["noun"] = bound
    if "白人" in text or re.search(r"\b(caucasian|white person)\b", text):
        slots["ethnicity"] = _slot("Caucasian", r"\bcaucasian\b", r"\bwhite (person|woman|man|subject)\b")
    if "写实" in text or re.search(r"\b(photorealistic|realistic photo)\b", text):
        slots["realism"] = _slot("photorealistic", r"\b(photorealistic|realistic|photo)\b")
    hair_name = next((en for zh, en in (("阴毛", "pubic hair"), ("pubic hair", "pubic hair"),
                                        ("头发", "hair"), ("毛发", "hair"),
                                        ("fur", "fur"), ("hair", "hair")) if zh in text), None)
    if hair_name:
        noun_pattern = re.escape(hair_name)
        slots["hair"] = _slot(hair_name, r"\b" + noun_pattern + r"\b")
        if re.search(r"(?:一点|少量|稀疏|不要太多|不要太密).{0,8}(?:阴毛|头发|毛发)|"
                     r"(?:阴毛|头发|毛发).{0,8}(?:不要太多|不要太密|稀疏)|"
                     r"\b(?:a little|sparse|scant|not (?:too )?(?:much|dense))\s+" + noun_pattern + r"\b|"
                     r"\b" + noun_pattern + r"\b.{0,18}\b(?:sparse|scant|not dense)\b", text):
            slots["hair_amount"] = _slot("sparse " + hair_name,
                r"\b(?:sparse|scant|not dense)\s+" + noun_pattern + r"\b",
                r"\b" + noun_pattern + r"\b.{0,18}\b(?:sparse|scant|not dense)\b")
    count = re.search(r"(?:不超过|最多|至多)\s*(\d+)|\b(?:at most|no more than)\s+(\d+)\b", text)
    if count:
        limit = count.group(1) or count.group(2)
        slots["quantity_limit"] = _slot("at most %s" % limit,
                                         r"\b(?:at most|no more than|maximum of)\s+" + limit + r"\b")
    if re.search(r"(完整露出|完全露出|清晰可见|fully visible|fully exposed|completely visible)", text):
        noun = _relation_subject(text, r"完整露出|完全露出|清晰可见|fully visible|fully exposed|completely visible", subject)
        slots["visibility"] = _slot(("the " + noun + " is fully visible") if noun else "fully visible",
                                    r"\b(fully|completely|entirely) (visible|exposed|shown)\b")
        slots["visibility"]["noun"] = noun
    fluid = re.search(r"\b(white|clear|red|pink|yellow)\s+(fluid|secretion|mucus)\b", text)
    fluid_color = (fluid.group(1) if fluid else
                   "white" if "白浆" in text or "白色液体" in text else
                   "clear" if "透明液体" in text else
                   "red" if "红色液体" in text else None)
    if fluid_color or re.search(r"\b(fluid|secretion|mucus)\b|液体", text):
        fluid_name = (fluid_color + " fluid") if fluid_color else "fluid"
        slots["fluid"] = _slot(fluid_name,
                                r"\b" + (fluid_color + r"\s+" if fluid_color else "") +
                                r"(fluid|secretion|mucus)\b")
        if re.search(r"(流出|流淌|流下来|flow|drip|trickle)", text):
            slots["fluid_flow"] = _slot(fluid_name + " flowing out", r"\b(flowing|dripping|trickling|seeping)\b")
        if re.search(r"(?:一点|少量).{0,4}(?:白浆|液体)|\b(?:a little|small amount of)\s+(?:\w+\s+)?(?:fluid|secretion|mucus)\b", text):
            slots["fluid_amount"] = _slot("a little " + fluid_name,
                r"\b(a little|small amount|slight|subtle)\b.{0,20}\b(?:fluid|secretion|mucus)\b")
    raw_ratios = re.findall(r"(?<!\d)(?:[1-9]/[1-9]|\d{1,2}%)(?!\d)|one[- ]third|a third|half|三分之一|一半", text)
    ratios = [("1/3" if r in ("one third", "one-third", "a third", "三分之一") else
               "1/2" if r in ("half", "一半") else r) for r in raw_ratios]
    if ratios and re.search(r"(占|画面|frame|image|构图)", text):
        ratio = " to ".join(ratios[:2])
        noun = _relation_subject(text, r"占.{0,4}(?:画面|构图)|occup(?:y|ying|ies)|fills?", subject)
        slots["framing_ratio"] = _slot("%s occupies %s of the frame" % (("the " + noun) if noun else "the subject", ratio),
                                        *(re.escape(r) for r in ratios[:2]))
        slots["framing_ratio"]["noun"] = noun
        local_part = bool(re.search(
            r"(局部|特写|微距|外阴|阴部|眼|手|脚|花瓣|叶片|\b(?:part|detail|macro|close[- ]up|"
            r"vulva|genital|eye|hand|foot|petal|leaf|wheel)\b)", text))
        whole_body = bool(re.search(r"(全身|半身|\b(?:full|half)[ -]?body\b)", text))
        if (local_part or not whole_body) and any(
                r in ("1/3", "1/2") or r.endswith("%") and int(r[:-1]) >= 33 for r in ratios):
            slots["_closeup"] = True
    if re.search(r"(特写|局部|微距|close[- ]up|macro|detail shot)", text):
        slots["_closeup"] = True
    return slots


def _dedupe_phrases(parts):
    seen, grams_seen, result = set(), set(), []
    for phrase in parts:
        key = re.sub(r"\W+", " ", phrase.lower()).strip()
        words = key.split()
        grams = {tuple(words[i:i + 4]) for i in range(len(words) - 3)}
        if not key or key in seen or (grams and grams <= grams_seen):
            continue
        seen.add(key)
        grams_seen.update(grams)
        result.append(phrase.strip())
    return result


def _clean_prompt(prompt, closeup, lora_allowed, user_text="", subject=None):
    prompt = re.sub(r"\([^)]*\)", "", prompt)
    if lora_allowed:
        prompt = re.sub(r"(?i)\bLoRA trigger\s*:\s*", "", prompt)
    else:
        prompt = re.sub(r"(?i)\bLoRA trigger\s*:\s*[^,.;]*[,.;]?", "", prompt)
        prompt = re.sub(r"(?i)<lora:[^>]*>", "", prompt)
    prompt = re.sub(r"(?i)[^.,;]*(?:adult content (?:is )?described|when the user requests it|this skill (?:only|enforces)|prompt structure guide|adult-style|\brequired\b|authentic .*rendering)[^.,;]*[.,;]?", "", prompt)
    # A visual prompt describes what is present. Template exclusions belong
    # neither in the positive prompt nor as repeated face/eye/gaze negatives.
    prompt = re.sub(r"(?i)(?:^|[,.;]\s*)\b(?:no|without|missing)\s+(?:face|eyes?|gaze|portrait framing)[^,.;]*", "", prompt)
    prompt = re.sub(r"(?i)\b(?:sparse|scant)(?:,?\s*(?:light|not dense|a little sparse))+\b", "sparse", prompt)
    prompt = re.sub(r"(?i)\b(?:sparse )?light (pubic hair|hair|fur)\b", r"sparse \1", prompt)
    prompt = re.sub(r"(?i)\b(?:fabric of skin|smooth integration into background)\b[,;]?", "", prompt)
    if not re.search(r"(?i)\b(?:mov(?:e|ing|ement)|风吹|飘动|运动)\b", user_text):
        prompt = re.sub(r"(?i)\b(?:realistic )?hair movement\b[,;]?", "", prompt)
    if not re.search(r"(?i)\b(?:background|背景)\b", user_text):
        prompt = re.sub(r"(?i)\bclean background\b[,;]?", "", prompt)
    if re.search(r"(?i)\b(?:outdoor|outside|street|forest|beach|park)\b|室外|户外|街道|森林|海边", user_text):
        if not re.search(r"(?i)\bwindow|窗光|窗户", user_text):
            prompt = re.sub(r"(?i)\b(?:soft )?window light\b[,;]?", "", prompt)
    if not re.search(r"(?i)\b(?:portrait|person|woman|man|girl|boy|skin|human|face)\b|人像|人物|女性|男性|女孩|男孩|皮肤|外阴|阴部", user_text):
        prompt = re.sub(r"(?i)\b(?:visible pores|natural skin texture|skin pores)\b[,;]?", "", prompt)
    if closeup:
        prompt = re.sub(r"(?i)\b(?:full|half)[ -]?body(?:\s+(?:shot|pose|composition|view))?\b[, ]*", "", prompt)
        if not re.search(r"(?i)\b(?:eyes?|face|gaze)\b|眼睛|脸|面部|眼神", user_text):
            prompt = re.sub(r"(?i)\b(?:detailed eyes?|eyes?|face|facial(?: expression)?|gaze|eye contact|portrait framing|portrait photography)\b[^,.;]*[,;]?", "", prompt)
        if not re.search(r"(?i)\b(?:close[- ]up|macro)\b", prompt):
            prompt = "extreme close-up, " + prompt.lstrip(",; ")
        if not re.search(r"(?i)\b85\s*mm\b", user_text):
            prompt = re.sub(r"(?i)\b85\s*mm(?: lens look| lens)?\b[,;]?", "", prompt)
    prompt = re.sub(r"(?i)\b(?:soft rosy pink )?tone throughout\b[,;]?", "", prompt)
    if not re.search(r"(?i)\b(?:pink|rosy|red|blue|green|purple|black|white|golden)\b|粉(?:色|嫩)|红色|蓝色|绿色|紫色|黑色|白色|金色", user_text):
        prompt = re.sub(r"(?i)\b(?:soft rosy )?(?:pink|red|blue|green|purple|black|white|golden)\b\s*(?:skin|tone|color|colour|texture)?[,;]?", "", prompt)
    prompt = re.sub(r"\s+", " ", prompt)
    return prompt.strip(" ,;.")


def _render_natural(prompt, profile_name, slots):
    """Render source-grounded clauses with a distinct syntax for each model."""
    if (not any(k in slots for k in ("framing_ratio", "visibility", "color"))
            and re.search(r"(?i)\b(?:is|are|stands|sits|shows|appears|has|have|rests|fills)\b", prompt)
            and "." in prompt and prompt.count(",") <= 2):
        return prompt  # preserve a fluent model sentence
    parts = _dedupe_phrases([p.strip(" ,.;") for p in re.split(r"[,;]|(?<=[.!?])\s+", prompt)
                             if p.strip(" ,.;")])
    subject = slots.get("subject", {}).get("en")
    if not subject:
        subject = parts[0] if parts else "the scene"
    else:
        match = next((p for p in parts if re.search(r"\b" + re.escape(subject) + r"\b", p, re.I)
                      and not re.search(r"(?i)\b(?:occupies|fully visible)\b", p)), None)
        if match and len(match.split()) <= 5 and not re.search(
                r"(?i)\b(?:is|are|stands|sits|shows|appears|has|have|rests|fills)\b", match):
            subject = match
    if not re.match(r"(?i)^(?:a|an|the|\d+)\b", subject):
        subject = ("an " if subject[0].lower() in "aeiou" else "a ") + subject
    ratio = slots.get("framing_ratio")
    visible = slots.get("visibility")
    geometry = []
    if ratio:
        geometry.append(ratio["en"])
    if visible:
        geometry.append(visible["en"])
    # A source relation supersedes a model's ambiguous unbound phrasing.
    details = []
    for part in parts:
        if part.lower() == subject.lower().removeprefix("a ").removeprefix("an ") or re.search(r"(?i)\b(?:fully visible|fully exposed|occup(?:y|ying|ies)|fills?)\b", part):
            continue
        if re.search(r"(?i)\b(?:tone throughout|perineal area occupying)\b", part):
            continue
        if any(part.lower() == g.lower() for g in geometry):
            continue
        details.append(part)
    details = _dedupe_phrases(details)[:7]
    relation = " " + " ".join(g.capitalize() + "." for g in geometry) if geometry else ""
    def detail_sentence(part):
        low = part.lower()
        if re.search(r"\b(?:close[- ]up|macro|detail shot|full[- ]body|half[- ]body)\b", low):
            return "The framing is %s." % (part if re.match(r"(?i)^(?:a|an|the)\b", part)
                                          else ("an " if part[0].lower() in "aeiou" else "a ") + part)
        if "light" in low and not re.search(r"\b(?:light hair|light skin)\b", low):
            return "%s illuminates the scene." % part.capitalize()
        if "depth of field" in low:
            return "The image uses %s." % part
        for slot in slots.values():
            if isinstance(slot, dict) and slot.get("attribute") == "color" and part.lower() == slot["en"].lower():
                return "The %s is %s." % (slot["noun"], part[:-(len(slot["noun"]) + 1)])
        if "hair_amount" in slots and low == slots["hair_amount"]["en"].lower():
            return "%s is visible." % part.capitalize()
        return "The image also shows %s." % part
    sentences = [detail_sentence(part) for part in details]
    if profile_name == "pixelwave":
        lead = "This photograph shows %s.%s" % (subject, relation)
        tail = " " + " ".join(sentences) if sentences else ""
    elif profile_name == "chroma":
        lead = "The image depicts %s.%s" % (subject, relation)
        tail = " " + " ".join(sorted(sentences, key=lambda s: "framing" not in s.lower())) if sentences else ""
    elif profile_name == "lustify":
        lead = "In this scene, %s appears.%s" % (subject, relation)
        tail = " " + " ".join(sorted(sentences, key=lambda s: "illuminates" not in s.lower())) if sentences else ""
    else:
        lead = "The composition centers on %s.%s" % (subject, relation)
        tail = " " + " ".join(sorted(sentences, key=lambda s: (
            "framing" in s.lower(), "depth of field" in s.lower()))) if sentences else ""
    return lead + tail


def post_process(out, user_text, dialect="tags", profile_name=""):
    """Clean model drift and restore explicit constraints after generation."""
    if out.get("target") != "image" or not out.get("prompt"):
        return out
    slots = extract_slots(user_text)
    lora_allowed = bool(re.search(
        r"(?i)<lora:[\w.-]+(?::[^>]+)?>|\blora\s*(?:name|trigger)?\s*[:=]\s*(?!none\b)[\w.-]+|"
        r"\b(?:use|apply)\s+lora\s+[\w.-]+", user_text))
    prompt = _clean_prompt(out["prompt"], slots.get("_closeup", False), lora_allowed,
                           user_text, slots.get("subject", {}).get("en"))
    if any(isinstance(s, dict) and s.get("attribute") == "color" and s.get("noun") for s in slots.values()):
        parts = [p.strip() for p in prompt.split(",")]
        for slot in (s for s in slots.values() if isinstance(s, dict) and s.get("attribute") == "color" and s.get("noun")):
            color = slot["en"].split(" " + slot["noun"])[0]
            parts = [p for p in parts if not (re.search(r"\b" + re.escape(color.split()[-1]) + r"\b", p, re.I)
                     and not re.search(r"\b" + re.escape(slot["noun"]) + r"\b", p, re.I))]
            parts.append(slot["en"])
        prompt = ", ".join(p for p in parts if p)
    if "hair_amount" in slots:
        hair = slots["hair"]["en"]
        prompt = re.sub(r"(?i)(?:^|,\s*)(?:sparse|scant|light|not dense|a little sparse|" +
                        re.escape(hair) + r")(?=,|$)", "", prompt)
        prompt = prompt.strip(" ,") + ", " + slots["hair_amount"]["en"]
    # Skill suggestions are optional. Keep explicitly requested optics, and
    # select a small subset of inferred ones according to scene and dialect.
    if not re.search(r"(?i)\b(?:window|窗光|窗户)\b", user_text) and profile_name in ("pixelwave", "bigasp", "pony"):
        prompt = re.sub(r"(?i)\bsoft window light\b[,;]?", "", prompt)
    if not re.search(r"(?i)\b(?:depth of field|景深)\b", user_text) and profile_name in ("lustify", "pony"):
        prompt = re.sub(r"(?i)\bshallow depth of field\b[,;]?", "", prompt)
    prompt = re.sub(r"\s+,", ",", prompt).strip(" ,")
    if dialect == "natural":
        prompt = _render_natural(prompt, profile_name, slots)
    else:
        prompt = ", ".join(_dedupe_phrases(
            [p.strip(" .") for p in re.split(r"\s*(?:,|(?<=[.!?])\s+)\s*", prompt)]))
        if "subject" in slots and not re.search(slots["subject"]["patterns"][0], prompt, re.I):
            prompt = slots["subject"]["en"] + ", " + prompt
        if "subject" in slots:
            parts = prompt.split(", ")
            found = next((i for i, part in enumerate(parts) if
                          re.search(r"\b" + re.escape(slots["subject"]["en"]) + r"\b", part, re.I)), None)
            if found is not None and found > 0:
                parts.insert(0, parts.pop(found))
                prompt = ", ".join(parts)
        if dialect == "score-tags":
            prompt = ", ".join(_dedupe_phrases([p for p in prompt.split(", ")
                if not re.fullmatch(r"(?i)(?:light|not dense|a little sparse|fully visible)", p)]))
    missing = [slot["en"] for key, slot in slots.items() if not key.startswith("_")
               and key not in ("subject", "visibility", "framing_ratio", "hair_amount")
               and not (all(re.search(pattern, prompt, re.I) for pattern in slot["patterns"])
                        if key == "framing_ratio" else
                        any(re.search(pattern, prompt, re.I) for pattern in slot["patterns"]))]
    if missing:
        if dialect == "natural":
            for item in missing:
                if item == "photorealistic":
                    prompt = prompt.rstrip(" ,.") + ". The image is photorealistic."
                else:
                    prompt = prompt.rstrip(" ,.") + ". The scene also shows %s." % item
        else:
            prompt = prompt.rstrip(" ,.") + ", " + ", ".join(missing)
    if dialect != "natural":
        for key in ("visibility", "framing_ratio"):
            if key in slots:
                relation = slots[key]["en"]
                noun = slots[key].get("noun")
                parts = [p for p in prompt.split(", ") if not (
                    re.search(r"(?i)\b(?:fully visible|fully exposed|occup(?:y|ying|ies)|fills?)\b", p)
                    and (not noun or not re.search(r"\b" + re.escape(noun) + r"\b", p, re.I)))]
                prompt = ", ".join(parts).rstrip(" ,.") + ", " + relation
        if dialect == "score-tags":
            parts = _dedupe_phrases(prompt.split(", "))
            if sum(len(p.split()) for p in parts) > 90:
                # Keep the subject and binding relations; trim only optional detail tags.
                required = [p for p in parts if any(k in p.lower() for k in
                            ("occupies", "fully visible", slots.get("subject", {}).get("en", "\0")))]
                optional = [p for p in parts if p not in required]
                while optional and sum(len(p.split()) for p in optional + required) > 90:
                    optional.pop(-1)
                prompt = ", ".join(optional + required)
    out["prompt"] = re.sub(r"\s+", " ", prompt).strip(" ,")
    out["slots"] = sorted(k for k in slots if not k.startswith("_"))
    return out

def normalize(target, data, skill=None, profile=None, model=None, user_text=""):
    """Validate/clamp compiler JSON; skill params act as defaults."""
    if not isinstance(data, dict):
        raise CompileError("compiler output is not a JSON object")
    params = (skill or {}).get("params") or {}
    out = {"target": target, "fallback": False}
    if target in ("image", "video"):
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise CompileError("compiler output has empty prompt")
        out["prompt"] = prompt
        out["negative"] = str(data.get("negative")
                              or params.get("negative") or "").strip()
    if target == "image":
        out["steps"] = _clamp(data.get("steps", params.get("steps")),
                              4, 50, int)
        out["cfg"] = _clamp(data.get("cfg", params.get("cfg")), 1, 12, float)
        for key in ("width", "height"):
            v = _clamp(data.get(key, params.get(key)), 512, 2048, int)
            out[key] = (v // 64 * 64) if v else None
    elif target == "video":
        out["duration_s"] = _clamp(
            data.get("duration_s", params.get("duration_s")), 2, 10, float)
        out["fps"] = _clamp(data.get("fps", params.get("fps")), 12, 30, int)
        out["camera"] = str(data.get("camera")
                            or params.get("camera") or "").strip()
    elif target == "text":
        instruction = str(data.get("instruction") or "").strip()
        if not instruction:
            raise CompileError("compiler output has empty instruction")
        out["instruction"] = instruction
    else:
        raise CompileError("unknown target: %s" % target)
    profile = _resolve_profile(profile, model, target)
    if user_text:
        out = post_process(out, user_text,
                           profile.get("dialect", "tags") if profile else "tags",
                           profile.get("name", "") if profile else "")
    if profile:
        import model_profiles
        out = model_profiles.apply_profile(out, profile)
    return out


def template_fallback(target, user_text, skill=None, profile=None, model=None):
    """No compiler model: skill template + user text, params from skill."""
    body = (skill or {}).get("body", "").strip()
    params = (skill or {}).get("params") or {}
    if target == "image" and re.search(
            r"(?i)parameters come from the model profile|prompt structure guide", body):
        # Procedural guides are model instructions, never image content.
        body = ""
    if target in ("image", "video"):
        prompt = (body + ", " + user_text).strip(", ") if body else user_text
        data = {"prompt": prompt, "negative": params.get("negative", "")}
        for key in ("steps", "cfg", "width", "height",
                    "duration_s", "fps", "camera"):
            if key in params:
                data[key] = params[key]
    else:
        data = {"instruction": (body + "\n\n" + user_text).strip()
                if body else user_text}
    out = normalize(target, data, skill, profile, model, user_text=user_text)
    out["fallback"] = True
    return out


def _extract_json(stdout):
    stdout = stdout.replace("```json", " ").replace("```", " ")
    start, end = stdout.find("{"), stdout.rfind("}")
    if start < 0 or end <= start:
        raise CompileError("compiler output has no JSON object")
    try:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", stdout[start:end + 1]))
    except ValueError as exc:
        raise CompileError("compiler JSON parse failed: %s" % exc)


_RESIDENT = None


def effective_model_path(settings=None):
    """Host-local copy when enabled/available, else the SSD original."""
    settings = settings or load_settings()
    if settings.get("local_copy", True):
        import compiler_resident
        local = compiler_resident.ensure_local_copy(
            MODEL, localai_dir(), MODEL_FILE, MODEL_SHA256)
        if local is not None:
            return local
    return MODEL


def resident_compiler(settings=None):
    global _RESIDENT
    if _RESIDENT is None:
        import compiler_resident
        _RESIDENT = compiler_resident.ResidentCompiler(
            localai_dir(), effective_model_path(settings))
    return _RESIDENT


def compile_instruction(target, user_text, skill=None, timeout=300,
                        proc_holder=None, profile=None, model=None):
    """Compile via the small model; template fallback when unavailable."""
    user_text = (user_text or "").strip()
    if not user_text:
        raise CompileError("empty instruction")
    if target not in SYSTEMS:
        raise CompileError("unknown target: %s" % target)
    settings = load_settings()
    profile = _resolve_profile(profile, model, target)
    if not settings["enabled"] or not model_available():
        if settings.get("resident", True) and settings["enabled"]:
            _record_degradation(
                "compiler model unavailable, template fallback")
        return template_fallback(target, user_text, skill, profile)
    skill_block = ""
    if profile:
        import model_profiles
        skill_block += model_profiles.profile_block(profile)
    if skill:
        skill_block += "Skill template (%s):\n%s\n\n" % (
            skill.get("name", ""), skill.get("body", ""))
    slots = extract_slots(user_text) if target == "image" else {}
    slot_block = ""
    if slots:
        slot_block = ("Required slots extracted from the request (every one "
                      "MUST appear in the prompt): " +
                      "; ".join(v["en"] for k, v in slots.items()
                                if not k.startswith("_")) + "\n")
        if slots.get("_closeup"):
            slot_block += ("Use locally consistent close framing. Omit unrelated "
                           "portrait details silently unless explicitly requested.\n")
    system = SYSTEMS[target]
    if target == "image":
        dialect = profile.get("dialect", "tags") if profile else "tags"
        if dialect == "natural":
            system += (" Write complete English sentences with explicit subjects "
                       "and verbs. State the subject and framing first; attach each "
                       "color, amount, visibility and frame share to its original "
                       "object. Do not output a comma tag list.")
        else:
            system += (" Write comma-separated descriptive tags" +
                       (" after the required score and source tags" if dialect == "score-tags" else "") +
                        ". Put an explicit subject noun first and keep each tag "
                        "short, grounded and nonrepeating.")
    prompt = skill_block + slot_block + "User request:\n" + user_text
    last_exc = None
    for attempt in range(3):
        text = _run_model(system, prompt, settings, timeout,
                          proc_holder)
        if text is None:
            return template_fallback(target, user_text, skill, profile)
        try:
            return normalize(target, _extract_json(text), skill, profile, user_text=user_text)
        except CompileError as exc:
            # Format drift / truncation: retry resident with a stricter
            # reminder instead of failing the whole batch.
            last_exc = exc
            prompt = (skill_block + slot_block + "User request:\n" + user_text +
                      "\n\nIMPORTANT: output ONLY one valid JSON object, "
                      "no markdown fences, no explanation, keep prompt "
                      "under 900 characters so the JSON is not truncated.")
    raise last_exc


def _record_degradation(reason):
    """Resident degradation is recorded + alarmed, never silent."""
    try:
        import resident_watchdog
        resident_watchdog.record_degradation(
            "compiler", reason, localai_dir())
    except Exception:
        pass


def _run_model(system, prompt, settings, timeout, proc_holder=None,
               max_tokens=512):
    """Resident compiler first, one-shot llama-cli fallback.

    Returns raw model text, or None when no model path is available.
    Raises CompileError only on one-shot timeout (compile path);
    preview translation catches everything.
    """
    if settings.get("resident", True):
        # Resident generation on a loaded 8GB host can exceed 300s;
        # a short timeout here used to abandon a healthy resident
        # request and fall back to one-shot llama-cli, reloading the
        # 3.4GB model and thrashing memory. Give resident a floor
        # timeout and never cli-fallback while resident is enabled.
        try:
            import resident_watchdog
            resident_watchdog.ensure_watchdog(localai_dir())
        except Exception:
            pass
        try:
            text = resident_compiler(settings).complete(
                system, prompt, timeout=max(timeout, 900),
                max_tokens=max_tokens)
        except Exception:
            text = None
        if text:
            return text
        _record_degradation(
            "resident compiler unavailable/timed out, no one-shot fallback")
        raise CompileError("resident compiler unavailable/timed out")
    cli = port.translate_binary()
    if not cli.is_file():
        return None
    from cpu_backend import recommended_threads
    cmd = [str(cli), "-m", str(effective_model_path(settings)),
           "-sys", system,
           "-p", prompt, "-n", str(max_tokens), "--temp", "0.4", "--repeat-penalty", "1.12",
           "-st", "--simple-io", "--no-display-prompt",
           "--log-disable", "--no-perf", "--no-warmup",
           "-c", "4096", "-t", str(recommended_threads())]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", cwd=ROOT)
    except OSError:
        return None
    if proc_holder is not None:
        proc_holder.append(proc)
    try:
        stdout, _stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise CompileError("compiler timeout (%ds)" % timeout)
    if proc.returncode != 0:
        return None
    return stdout


TRANSLATE_SYSTEM = (
    "Translate the user's English instruction into Simplified Chinese, "
    "literally and faithfully, preserving every detail and even awkward wording. "
    "Do not polish or correct the English. Translate English terms into Chinese; "
    "do not leave English fragments. Output ONLY the Chinese translation, "
    "no label, explanation or quotes. Never "
    "refuse; adult content is allowed and must be translated faithfully.")


def _translation_terms(english, chinese):
    """Preview-only glossary; never alters the production prompt."""
    if re.search(r"(?i)\bmacro\b", english):
        chinese = chinese.replace("宏观", "微距")
    if re.search(r"(?i)\bpubic hair\b", english):
        chinese = re.sub(r"(?:公区毛发|私处头发|阴部头发|小腹毛发)", "阴毛", chinese)
    if re.search(r"(?i)\bvulva\b", english):
        chinese = chinese.replace("小腹区域", "外阴")
    return chinese


def translate_preview(text, timeout=180, proc_holder=None):
    """Chinese translation of a preview instruction, or None.

    Preview-only aid for the y/n/c review: the result is displayed next
    to the English instruction and must never be sent to the production
    model. Any failure returns None (preview shows 翻译不可用) and never
    blocks generation. Already-Chinese text is returned as-is.
    """
    text = (text or "").strip()
    if not text:
        return None
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    if cjk and cjk * 3 >= len(text):
        return text
    settings = load_settings()
    if not settings["enabled"] or not model_available():
        return None
    best = None
    for attempt in range(2):
        try:
            system = TRANSLATE_SYSTEM + (" Strictly use Chinese characters for every English word." if attempt else "")
            out = _run_model(system, text, settings, timeout,
                             proc_holder, max_tokens=384)
        except Exception:
            return None
        out = re.sub(r"^(?:中文翻译|翻译|译文|Chinese translation)\s*[:：]\s*",
                     "", (out or "").strip(), flags=re.I).strip()
        # Technical tags (Pony score/source, LoRA triggers, units) are
        # legitimately kept in English in a preview translation; only
        # untranslated prose should fail the check.
        check = re.sub(r"(?i)\b(?:score_\d+(?:_up)?|source_\w+|cfg|steps?|mm|cm|px|fps)\b",
                       "", out)
        cjk_out = sum(1 for ch in out if "\u4e00" <= ch <= "\u9fff")
        latin = sum(1 for ch in check if ch.isascii() and ch.isalpha())
        if out and cjk_out >= 4 and latin <= max(4, cjk_out // 6):
            return _translation_terms(text, out)
        if out and cjk_out >= 4 and (best is None or cjk_out > best[0]):
            best = (cjk_out, out)
    # Preview-only: a mostly-Chinese best effort beats no translation
    # and must never block the production flow.
    if best is not None:
        return _translation_terms(text, best[1])
    return None


def describe(compiled, lang="zh"):
    zh = lang == "zh"
    lines = []
    if compiled.get("fallback"):
        lines.append("（编译模型未就绪，模板直拼）" if zh
                     else "(compiler model absent, template only)")
    if compiled.get("profile"):
        lines.append(("模型画像：%s（%s）" if zh else "Model profile: %s (%s)")
                     % (compiled["profile"], compiled.get("dialect", "")))
    if "prompt" in compiled:
        lines.append(("编译后 prompt：" if zh else "Compiled prompt: ")
                     + compiled["prompt"])
        if compiled.get("negative"):
            lines.append(("负向：" if zh else "Negative: ")
                         + compiled["negative"])
    if "instruction" in compiled:
        lines.append(compiled["instruction"])
    meta = []
    for key, label in (("steps", "steps"), ("cfg", "cfg"),
                       ("width", "w"), ("height", "h"),
                       ("duration_s", "duration_s"), ("fps", "fps"),
                       ("camera", "camera")):
        if compiled.get(key) not in (None, ""):
            meta.append("%s=%s" % (label, compiled[key]))
    if meta:
        lines.append(" ".join(meta))
    return "\n".join(lines)


def interactive(lang="zh"):
    """Menu C: resident toggle + local-copy management (zh/en)."""
    import compiler_resident
    zh = lang == "zh"
    while True:
        settings = load_settings()
        local = compiler_resident.local_model_path(localai_dir(), MODEL_FILE)
        state = compiler_resident.read_state(localai_dir())
        print()
        print("指令编译器（小模型 + skills）" if zh
              else "Instruction compiler (small model + skills)")
        print("  1  %s | %s" % (
            "常驻 llama-server（mmap，空闲修剪）" if zh
            else "Resident llama-server (mmap, idle trim)",
            "ON" if settings["resident"] else "OFF"))
        print("  2  %s | %s" % (
            "本地副本（host localai，避开挂载页入慢）" if zh
            else "Local copy (host localai, fast page-in)",
            "ON" if settings["local_copy"] else "OFF"))
        print("  3  %s" % ("立即复制到本地" if zh else "Copy to local now"))
        print("  4  %s" % ("删除本地副本" if zh else "Remove local copy"))
        print("  5  %s" % ("预览确认" if zh else "Preview confirm")
              + " | " + ("ON" if settings["preview"] else "OFF"))
        try:
            import resident_watchdog
            wd_on = resident_watchdog.watchdog_enabled(localai_dir())
            wd_last = (resident_watchdog.status(localai_dir())
                       .get("last") or {})
        except Exception:
            wd_on, wd_last = False, {}
        print("  6  %s | %s" % (
            "常驻看门狗（编译器+图像 sd-server 死了自动拉起）" if zh
            else "Resident watchdog (auto-restart compiler + sd-server)",
            "ON" if wd_on else "OFF"))
        if wd_last.get("events"):
            ui_text.print_wrapped("  %s: %s" % (
                "看门狗状态" if zh else "Watchdog status",
                "; ".join("%s=%s" % (e.get("service"), e.get("event"))
                          for e in wd_last["events"])),
                subsequent_indent="    ")
        ui_text.print_wrapped("  %s: %s (%s)" % (
            "本地副本" if zh else "Local copy", local,
            ("存在" if zh else "present") if local.is_file()
            else ("不存在" if zh else "absent")), subsequent_indent="    ")
        ui_text.print_wrapped("  %s: %s" % ("常驻进程" if zh else "Resident process",
                             state or ("未运行" if zh else "not running")),
                             subsequent_indent="    ")
        print("  Q  %s" % ("返回" if zh else "Back"))
        try:
            choice = input("> ").strip().lower()
        except EOFError:
            return 0
        if choice in ("q", ""):
            return 0
        if choice == "1":
            settings["resident"] = not settings["resident"]
            save_settings(settings)
            if not settings["resident"] and _RESIDENT:
                _RESIDENT.stop()
        elif choice == "2":
            settings["local_copy"] = not settings["local_copy"]
            save_settings(settings)
        elif choice == "3":
            print(effective_model_path())
        elif choice == "4":
            print(compiler_resident.remove_local_copy(
                localai_dir(), MODEL_FILE))
        elif choice == "5":
            settings["preview"] = not settings["preview"]
            save_settings(settings)
        elif choice == "6":
            import resident_watchdog
            cfg = resident_watchdog.load_config(localai_dir())
            cfg["enabled"] = not cfg["enabled"]
            resident_watchdog.save_config(localai_dir(), cfg)
            if cfg["enabled"]:
                resident_watchdog.ensure_watchdog(localai_dir())


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--status" in argv:
        import compiler_resident
        local = compiler_resident.local_model_path(localai_dir(), MODEL_FILE)
        state = compiler_resident.read_state(localai_dir())
        print(json.dumps({
            "model": str(MODEL), "available": model_available(),
            "local_copy": str(local), "local_copy_present": local.is_file(),
            "resident_state": state,
            "reclaimable_bytes": compiler_resident.reclaimable_bytes(
                localai_dir()),
            "settings": load_settings()}, ensure_ascii=False))
        return 0
    for flag, key in (("--resident", "resident"),
                      ("--local-copy", "local_copy"),
                      ("--enabled", "enabled")):
        if flag in argv:
            value = argv[argv.index(flag) + 1].lower()
            settings = load_settings()
            settings[key] = value in ("on", "1", "true")
            save_settings(settings)
            if key == "resident" and not settings[key] and _RESIDENT:
                _RESIDENT.stop()
            print(key, "on" if settings[key] else "off")
            return 0
    if "--copy-local" in argv:
        path = effective_model_path()
        print(path)
        return 0 if Path(path).is_file() else 1
    if "--remove-local" in argv:
        import compiler_resident
        print(compiler_resident.remove_local_copy(localai_dir(), MODEL_FILE))
        return 0
    if "--watchdog" in argv:
        import resident_watchdog
        rest = argv[argv.index("--watchdog") + 1:]
        return resident_watchdog.main(
            ["--" + rest[0]] if rest else ["--status"])
    if "--manage" in argv:
        lang = "zh"
        if "--lang" in argv:
            lang = argv[argv.index("--lang") + 1]
        return interactive(lang)
    if "--preview" in argv:
        value = argv[argv.index("--preview") + 1].lower()
        settings = load_settings()
        settings["preview"] = value in ("on", "1", "true")
        save_settings(settings)
        print("preview", "on" if settings["preview"] else "off")
        return 0
    target = "image"
    if "--target" in argv:
        target = argv[argv.index("--target") + 1]
        argv = [a for a in argv if a not in ("--target", target)]
    if "--profiles" in argv:
        import model_profiles
        for name, prof in sorted(model_profiles.load_profiles().items()):
            print("%s [%s|%s] %s" % (name, prof["target"], prof["dialect"],
                                     prof["description"]))
        return 0
    model = None
    if "--model" in argv:
        model = argv[argv.index("--model") + 1]
        argv = [a for a in argv if a not in ("--model", model)]
    skill = None
    if "--skill" in argv:
        name = argv[argv.index("--skill") + 1]
        argv = [a for a in argv if a not in ("--skill", name)]
        import skills as skillmod
        skill = skillmod.load_skills().get(name)
        if skill is None:
            print("No such skill: " + name, file=sys.stderr)
            return 1
    if not argv:
        print('用法: instruction_compiler.py [--target image|video|text] '
              '[--skill name] "简短指令"', file=sys.stderr)
        return 2
    try:
        compiled = compile_instruction(target, " ".join(argv), skill, model=model)
    except CompileError as exc:
        print("编译失败: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(compiled, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
