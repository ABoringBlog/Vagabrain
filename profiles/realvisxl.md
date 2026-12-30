---
name: realvisxl
description: RealVisXL SDXL 标签方言
aliases: balanced, fast, realvisxl, sdxl, realvis
target: image
dialect: tags
negative_policy: strong
negative: blurry, deformed hands, extra fingers, bad anatomy, plastic skin, watermark, cartoon, lowres, oversaturated
suffix: ultra detailed, sharp focus, photorealistic
steps: 28
steps_min: 20
steps_max: 40
cfg: 5.0
cfg_min: 3.5
cfg_max: 7.0
width: 1024
height: 1024
strength: 0.75
lora_position: after-subject
---
SDXL tag dialect: comma-separated descriptive tags, subject first, then clothing/pose, environment, lighting, camera tags. Quality tags at the end. A strong negative prompt matters: always include anatomy/hand/blur negatives. If the user explicitly provides a LoRA name or trigger, place those words after the subject tags. Lightning variant uses the same dialect with far fewer steps when the user picks the fast tier.
