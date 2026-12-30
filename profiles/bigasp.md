---
name: bigasp
description: bigASP FLUX.2 Klein 自然语言方言
aliases: bigasp, bigasp-3, flux2, klein
target: image
dialect: natural
negative_policy: none
steps: 20
steps_min: 16
steps_max: 30
cfg: 3.5
cfg_min: 2.5
cfg_max: 5.0
width: 1024
height: 1536
strength: 0.75
lora_position: after-subject
---
FLUX.2 Klein dialect: build a rich but concise paragraph of complete English sentences. Center the explicit subject and its framing before describing grounded material, lighting and camera details in that order. Every color, visibility and proportion belongs to a named object. Do not add unsupported background or motion, tag chains, or exclusions in the positive text. Negative stays empty and profile defaults govern parameters. Include LoRA words only when supplied by the user.
