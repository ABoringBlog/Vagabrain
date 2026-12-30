---
name: lustify
description: Lustify Krea2 自然语言方言
aliases: lustify, krea2, krea
target: image
dialect: natural
negative_policy: standard
negative: blurry, deformed hands, extra fingers, bad anatomy, plastic skin, watermark, cartoon
steps: 8
steps_min: 8
steps_max: 12
cfg: 1.0
cfg_min: 1.0
cfg_max: 2.0
width: 1024
height: 1536
strength: 0.75
lora_position: after-subject
---
Krea2 turbo dialect: write a scene-led paragraph of complete sentences. Establish the explicit subject, then its requested framing and frame share, followed by relevant light and visible texture. Name the object of any visibility or proportion requirement. Use close framing for a local detail and retain full-body framing when explicitly requested. Omit unrelated face and eye details silently. Do not output tag chains or style names. Profile defaults govern parameters; LoRA words appear only when supplied by the user.
