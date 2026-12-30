---
name: pony
description: CyberRealistic Pony score 标签方言
aliases: pony, cyberrealistic-pony, cyberrealistic
target: image
dialect: score-tags
prefix: score_9, score_8_up, score_7_up, source_photo
negative_policy: strong
negative: score_6, score_5, score_4, blurry, deformed hands, extra fingers, bad anatomy, watermark, lowres
steps: 30
steps_min: 25
steps_max: 40
cfg: 7.0
cfg_min: 5.0
cfg_max: 9.0
width: 1024
height: 1024
strength: 0.75
lora_position: after-subject
---
Pony dialect: after the required score and source prefix, state an explicit subject noun immediately. Use short comma-separated visual tags, one attribute per tag, with color, amount, visibility and frame share attached to their named objects. Express each meaning once and omit inapplicable details silently. Negative carries low score and baseline terms plus at most two distinct additions. Profile defaults govern parameters. Use LoRA words only when supplied by the user, after the subject.
Never put score_7_up, score_8_up, or score_9 in the negative prompt.
