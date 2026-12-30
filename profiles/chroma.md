---
name: chroma
description: Chroma1-HD 自然语言方言
aliases: chroma, chroma1-hd
target: image
dialect: natural
negative_policy: standard
negative: blurry, deformed hands, watermark
steps: 40
steps_min: 30
steps_max: 50
cfg: 4.0
cfg_min: 3.0
cfg_max: 6.0
width: 1024
height: 1024
strength: 0.75
lora_position: after-subject
---
Chroma dialect: use complete English sentences with an explicit subject and verb. Name the subject and composition first, then describe only visible physical structure, material and light with clear ownership of each property. Do not infer hands or anatomy outside the requested frame, and do not write comma-separated tag lists. Keep the profile negative baseline concise, and use profile parameters. Include LoRA words only when supplied by the user.
