"""Shared sd-cli model flags for Windows and macOS."""
TIERS = {
 "max": (20, ["--diffusion-model","models/flux1-dev/flux1-dev-Q5_K_S.gguf","--t5xxl","models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf","--clip_l","models/flux1-dev/clip_l.safetensors","--vae","models/flux1-dev/ae.safetensors","--cfg-scale","1.0","--guidance","3.5"]),
 "balanced": (28, ["-m","models/realvisxl-v5/RealVisXL_V5.0_fp16.safetensors","--cfg-scale","5.0","--type","q8_0"]),
 "fast": (6, ["-m","models/realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors","--cfg-scale","1.5","--type","q8_0"]),
 "chroma": (40, ["--diffusion-model","models/chroma1-hd/Chroma1-HD-Q8_0.gguf","--t5xxl","models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf","--vae","models/flux1-dev/ae.safetensors","--cfg-scale","3.0","--sampling-method","euler","--scheduler","beta","--extra-sample-args","alpha=0.45,beta=0.45"]),
 "lustify": (8, ["--diffusion-model","models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors","--llm","models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf","--vae","models/lustify/wan_2.1_vae.safetensors","--cfg-scale","1.0","--sampling-method","euler","--scheduler","simple","--flow-shift","1.15"]),
 "pixelwave": (4, ["--diffusion-model","models/pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf","--t5xxl","models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf","--clip_l","models/flux1-dev/clip_l.safetensors","--vae","models/flux1-dev/ae.safetensors","--cfg-scale","1.0","--sampling-method","euler","--scheduler","flux"]),
 "bigasp": (20, ["--diffusion-model","models/bigasp-3/3fph2juh_flux2klein9b.safetensors","--llm","models/bigasp-3/Qwen3-8B-Q8_0.gguf","--vae","models/bigasp-3/flux2-vae.safetensors","--cfg-scale","4.0","--sampling-method","euler","--scheduler","flux2"]),
 "pony": (30, ["-m","models/cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors","--cfg-scale","5.0","--clip-skip","2","--sampling-method","dpm++2m","--scheduler","karras"]),
}
