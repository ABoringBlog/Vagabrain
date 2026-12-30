#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Model profiles: per-model prompt dialect for the instruction compiler.

Skill decides WHAT style; profile decides HOW this model wants it said.
One markdown file per model in <root>/profiles/ (defaults, SSD program
area); user profiles in <localai>/profiles/ win on name collision, so a
custom model gets a profile by dropping one file there.

Frontmatter:
    name / aliases (tier keys + display names) / target image|video
    dialect: natural | tags | score-tags | shot
    prefix / suffix: required prompt affixes (added when missing)
    negative_policy: none | standard | strong
    negative: default negative phrases
    steps/cfg/width/height/strength or duration_s/fps/camera defaults
    steps_min/steps_max/cfg_min/cfg_max: advisory sweet-spot range
    lora_position: start | after-subject | end
Body: dialect instructions handed to the compiler model.
"""
import os
import re
from pathlib import Path

ROOT = Path(os.environ.get("AI_ROOT") or Path(__file__).resolve().parent).resolve()
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def localai_dir():
    try:
        import local_storage as storage
        return storage.storage_dir()
    except Exception:
        return Path(os.environ.get("LOCALAI_HOME") or Path.home() / "localai")


def parse_profile(text, source):
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    meta, i = {}, 1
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
    ranges = {}
    for key, cast in (("steps_min", int), ("steps_max", int),
                      ("cfg_min", float), ("cfg_max", float)):
        if meta.get(key):
            try:
                ranges[key] = cast(meta[key])
            except ValueError:
                pass
    return dict(
        name=name, source=source, body=body, params=params, ranges=ranges,
        target=meta.get("target", "image").strip().lower(),
        dialect=meta.get("dialect", "natural").strip().lower(),
        aliases=[a.strip().lower() for a in
                 re.split(r"[,，、]", meta.get("aliases", "")) if a.strip()],
        prefix=meta.get("prefix", "").strip(),
        suffix=meta.get("suffix", "").strip(),
        negative_policy=meta.get("negative_policy", "standard").strip().lower(),
        lora_position=meta.get("lora_position", "after-subject").strip().lower(),
        description=meta.get("description", "").strip())


def _load_dir(directory, source):
    found = {}
    try:
        files = sorted(Path(directory).glob("*.md"))
    except OSError:
        return found
    for f in files:
        try:
            profile = parse_profile(f.read_text(encoding="utf-8"), source)
        except OSError:
            profile = None
        if profile:
            profile["path"] = str(f)
            found[profile["name"]] = profile
    return found


def load_profiles():
    profiles = _load_dir(ROOT / "profiles", "default")
    profiles.update(_load_dir(localai_dir() / "profiles", "user"))
    return profiles


def resolve_profile(model, target=None):
    """Profile for a tier key / model name / custom:<id>; None if unknown."""
    if not model:
        return None
    key = str(model).strip().lower()
    if key.startswith("custom:"):
        key = key[7:]
    profiles = load_profiles()
    candidates = [profiles[key]] if key in profiles else []
    if not candidates:  # exact alias match beats substring match
        candidates = [p for p in profiles.values() if key in p["aliases"]]
    if not candidates:
        for profile in profiles.values():
            names = [profile["name"].lower()] + profile["aliases"]
            if any(key and (key in n or n in key) for n in names):
                candidates.append(profile)
    for profile in candidates:
        if target is None or profile["target"] == target:
            return profile
    return candidates[0] if candidates else None


def _phrases(text):
    return [x.strip() for x in str(text or "").split(",") if x.strip()]

def _dedupe(phrases):
    seen,out=set(),[]
    for x in phrases:
        k=re.sub(r"[\W_]+", " ", x.lower()).strip()
        if k not in seen:
            seen.add(k); out.append(x)
    return out


_NEGATIVE_FAMILIES = (
    ("blurry", "blurred", "out of focus", "soft focus"),
    ("deformed hands", "bad hands", "malformed hands"),
    ("extra fingers", "too many fingers", "additional fingers"),
    ("bad anatomy", "deformed anatomy", "anatomical error", "anatomy distortion"),
    ("plastic skin", "waxy skin", "smooth skin"),
    ("lowres", "low resolution", "poor resolution"),
    ("oversaturated", "over saturated", "too saturated"),
    ("unwanted face", "unwanted eyes", "unwanted gaze", "face in frame",
     "eyes in frame", "gaze at camera"),
)


def _negative_key(phrase):
    key = re.sub(r"[\W_]+", " ", phrase.lower()).strip()
    for family in _NEGATIVE_FAMILIES:
        if key in family:
            return family[0]
    return key


def _valid_negative(phrase):
    return not re.search(r"(?i)\bscore_[789](?:_up)?\b|\b(?:no|missing|without)\b", phrase)


def _merge_negative(base, extra, policy):
    result, seen = [], set()
    baseline = _dedupe(base)
    for phrase in baseline + extra:
        if not _valid_negative(phrase):
            continue
        key = _negative_key(phrase)
        if key and key not in seen:
            result.append(phrase)
            seen.add(key)
    # Keep every profile baseline, then at most two distinct additions.
    result = result[:len(baseline) + 2]
    return ", ".join(result)

def apply_profile(compiled, profile):
    """Deterministic enforcement: profile defaults ALWAYS win over
    skill/compiler steps/cfg/size (skill never overrides profile);
    prefix/suffix force-assembled; negative policy code-enforced."""
    if not profile or compiled.get("target") not in ("image", "video"):
        return compiled
    out=dict(compiled); out["profile"]=profile["name"]; out["dialect"]=profile["dialect"]
    prompt=out.get("prompt","").strip()
    # strip any existing affix phrases, then force-assemble
    affix={x.lower().strip(" .") for x in _phrases(profile["prefix"])+_phrases(profile["suffix"])}
    if affix:
        kept=[x for x in _phrases(prompt) if x.lower().strip(" .") not in affix]
        # A natural sentence must never be split and rejoined as tags.
        if profile["dialect"] in ("tags", "score-tags"):
            prompt=", ".join(kept)
        else:
            for a in affix:
                prompt=re.sub(re.escape(a)+r"[, ]*","",prompt,flags=re.I).strip(", ")
    if profile["prefix"]:
        prompt=profile["prefix"]+", "+prompt.lstrip(", ")
    if profile["suffix"]:
        prompt=prompt.rstrip(", ")+", "+profile["suffix"]
    out["prompt"]=prompt
    policy=profile["negative_policy"]; base=_phrases(profile["params"].get("negative",""))
    if policy=="none":
        out["negative"]=""
    else:
        extra=_phrases(out.get("negative",""))
        out["negative"]=_merge_negative(base, extra, policy)
    # profile defaults override skill/compiler for quality params
    for key in ("steps","cfg","width","height","duration_s","fps","camera","strength"):
        if profile["params"].get(key) not in (None,""):
            out[key]=profile["params"][key]
    return out


def profile_block(profile):
    """Compiler-model instruction block describing the dialect."""
    if not profile:
        return ""
    par = profile.get("params", {})
    size = ""
    if par.get("width") and par.get("height"):
        size = ("Native size is exactly %sx%s; output that width/height.\n"
                % (par["width"], par["height"]))
    return ("Model profile (%s, dialect=%s, negative_policy=%s, "
            "LoRA trigger position=%s only when the user explicitly provides a LoRA name or trigger):\n%s%s\n\n" % (
                profile["name"], profile["dialect"],
                profile["negative_policy"], profile["lora_position"],
                size, profile["body"]))
