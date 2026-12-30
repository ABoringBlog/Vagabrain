---
name: pixelwave
description: PixelWave FLUX.1-schnell 自然语言方言
aliases: pixelwave, max, flux, flux.1, schnell
target: image
dialect: natural
negative_policy: none
steps: 4
steps_min: 4
steps_max: 8
cfg: 1.0
cfg_min: 1.0
cfg_max: 1.5
width: 1024
height: 1024
strength: 0.75
lora_position: after-subject
---
FLUX.1 schnell dialect: use a photograph-caption sentence with an explicit subject and verb, then short complete sentences for requested framing and visible details. Describe action, environment, light and lens only when supported by the request or scene. Never write a comma chain of tags, score tags or quality-tag spam. Negative stays empty. Profile defaults govern parameters. Include LoRA words only when supplied by the user.
