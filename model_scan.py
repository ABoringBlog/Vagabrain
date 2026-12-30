"""Automatic ModelSpec generation by scanning model component files.

The image runners describe a tier as a flat sd-cli token list, e.g.
    --diffusion-model models/.../x.gguf --t5xxl models/.../t.gguf
    --clip_l models/.../c.safetensors --vae models/.../ae.safetensors
    --cfg-scale 1.0 ...

This module classifies those component paths and stats the files
(read-only; sizes only, never reads weights) to build a planner
ModelSpec. Missing files (model not deployed yet, dry-run on a fresh
machine) contribute 0 bytes and are reported, so planning degrades to
the fixed-flag behaviour instead of crashing the menu.

Stdlib only. No quality-affecting values are invented: cfg/steps/size
come from the caller's original tier definition.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Optional, Sequence

from memory_planner import ModelSpec

# sd-cli flags whose value is a model component file, by planner bucket.
_DIFFUSION_FLAGS = ("--diffusion-model", "-m", "--model")
_TEXT_ENCODER_FLAGS = ("--t5xxl", "--clip_l", "--clip_g", "--llm",
                       "--llm_vision", "--clip_vision", "--t5xxl_second")
_VAE_FLAGS = ("--vae",)
_COMPONENT_FLAGS = {}
for _f in _DIFFUSION_FLAGS:
    _COMPONENT_FLAGS[_f] = "diffusion"
for _f in _TEXT_ENCODER_FLAGS:
    _COMPONENT_FLAGS[_f] = "text_encoder"
for _f in _VAE_FLAGS:
    _COMPONENT_FLAGS[_f] = "vae"


@dataclass
class ScanResult:
    spec: ModelSpec
    components: dict = field(default_factory=dict)   # bucket -> [paths]
    missing: list = field(default_factory=list)      # paths not on disk
    single_file: bool = False  # -m checkpoint bundling TE+VAE inside


def _cfg_from_tokens(tokens: Sequence[str], default: float = 1.0) -> float:
    for i, tok in enumerate(tokens[:-1]):
        if tok == "--cfg-scale":
            try:
                cfg = float(tokens[i + 1])
            except ValueError:
                return default
            # nan/inf parse as floats but are not usable CFG values:
            # inf would claim batched CFG + double streaming, nan
            # compares false everywhere and silently plans sequential.
            return cfg if math.isfinite(cfg) else default
    return default


def scan_tokens(tokens: Sequence[str], root: str, name: str,
                width: int, height: int, steps: int,
                arch: str = "other",
                cfg: Optional[float] = None) -> ScanResult:
    """Build a ModelSpec from a tier token list rooted at `root`.

    Relative component paths resolve against root (the program/SSD
    folder); absolute paths are used as-is. A single-file checkpoint
    (-m) counts its whole size as diffusion bytes: conservative for
    budgeting, since TE/VAE live inside the same file and stream with it.
    """
    sizes = {"diffusion": 0, "text_encoder": 0, "vae": 0}
    components: dict = {"diffusion": [], "text_encoder": [], "vae": []}
    missing: list = []
    single_file = False
    i = 0
    while i < len(tokens):
        bucket = _COMPONENT_FLAGS.get(tokens[i])
        if bucket is None:
            i += 1
            continue
        if i + 1 >= len(tokens):
            # A trailing component flag has no value: the component
            # set is partial, so report it missing (bounded fixed
            # fallback) instead of planning against the rest as if
            # the model were complete.
            missing.append(tokens[i] + " (no value)")
            break
        raw = tokens[i + 1]
        path = raw if os.path.isabs(raw) else os.path.join(root, raw)
        components[bucket].append(path)
        if tokens[i] in ("-m", "--model"):
            single_file = True
        try:
            # Only a non-empty regular file is a usable component.
            # getsize() on a directory succeeds with a tiny metadata
            # size, and an empty placeholder stats as 0 -- both would
            # make the planner budget for a near-zero model and pick
            # resident placement for weights that are not really there.
            if not os.path.isfile(path):
                raise OSError("not a regular file")
            size = os.path.getsize(path)
            if size <= 0:
                raise OSError("empty component file")
            sizes[bucket] += size
        except OSError:
            missing.append(path)
        i += 2
    spec = ModelSpec(
        name=name,
        diffusion_bytes=sizes["diffusion"],
        text_encoder_bytes=sizes["text_encoder"],
        vae_bytes=sizes["vae"],
        width=width, height=height, steps=steps,
        cfg=(_cfg_from_tokens(tokens) if cfg is None
             else cfg if math.isfinite(cfg) else 1.0),
        arch=arch,
    )
    return ScanResult(spec=spec, components=components,
                      missing=missing, single_file=single_file)


def scan_paths(name: str, diffusion: Sequence[str] = (),
               text_encoder: Sequence[str] = (),
               vae: Sequence[str] = (),
               width: int = 512, height: int = 512, steps: int = 20,
               cfg: float = 1.0, arch: str = "other") -> ScanResult:
    """Same scan from explicit component path lists (custom models)."""
    tokens: list = []
    for p in diffusion:
        tokens += ["--diffusion-model", p]
    for p in text_encoder:
        tokens += ["--llm", p]
    for p in vae:
        tokens += ["--vae", p]
    return scan_tokens(tokens, root="", name=name, width=width,
                       height=height, steps=steps, arch=arch, cfg=cfg)
