#!/usr/bin/env python3
"""Windows image launcher, parameter-aligned with run-image.sh.
Requires a Windows sd-cli.exe (AI_SD_CLI or runtime/sd-cpp-win/sd-cli.exe
or a built sd-cpp-windows tree). Linux sd-cli is never invoked.
Usage: run-image-win.py <tier> "prompt" [W] [H] [steps]
       run-image-win.py upscale <input.png> [output.png] [factor]
Env: IMAGE_SEED, IMAGE_NEGATIVE, IMAGE_DRY_RUN=1, IMAGE_UPSCALE=1,
     IMAGE_UPSCALE_FACTOR, IMAGE_THREADS
"""
import os, subprocess, sys, datetime
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import local_storage as storage
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from importlib import util as _u
_spec = _u.spec_from_file_location("frw", str(Path(__file__).resolve().parent.parent / "firstrun-win.py"))
frw = _u.module_from_spec(_spec); _spec.loader.exec_module(frw)
ROOT = frw.ROOT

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
COMMON = ["--params-backend","disk","--vae-tiling"] + (["--mmap"] if frw.load_settings()["mmap"] else ["--no-mmap"])

def absolutize(args):
    out=[]
    for a in args:
        out.append(str(ROOT/a) if a.startswith("models/") else a)
    return out

def run_sd(sd, args, log):
    cmd=[str(sd)]
    th=os.environ.get("IMAGE_THREADS","")
    if th.isdigit() and int(th)>0:
        cmd+=["--threads",th]
    cmd+=args
    if os.environ.get("IMAGE_DRY_RUN"):
        print("DRY-RUN:", subprocess.list2cmdline(cmd)); return 0
    with open(log,"ab") as lf:
        p=subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in p.stdout:
            sys.stdout.buffer.write(line); sys.stdout.buffer.flush(); lf.write(line)
        return p.wait()

def upscale(sd, inp, out, factor, log):
    if factor not in (2,4,8,16):
        print("FAILED upscale factor must be 2, 4, 8 or 16"); return 2
    repeats={2:1,4:1,8:2,16:2}[factor]; half=factor in (2,8)
    model=ROOT/"models/upscaler/4x-UltraSharp.pth"
    if not model.is_file():
        print("FAILED upscale model missing:",model); return 1
    sd_out=out.with_name(out.stem+"-tmp.png") if half else out
    rc=run_sd(sd,(["--mmap"] if frw.load_settings()["mmap"] else ["--no-mmap"])+["-M","upscale","-i",str(inp),"--upscale-model",str(model),
                  "--upscale-repeats",str(repeats),"--upscale-tile-size","128","-o",str(sd_out)],log)
    if os.environ.get("IMAGE_DRY_RUN"):
        print("UPSCALED:",out); return 0
    if rc==0 and half and sd_out.is_file():
        rc=subprocess.call([sys.executable,"-B",str(ROOT/"png_half.py"),str(sd_out),str(out)])
        if rc==0:
            try: sd_out.unlink()
            except OSError: pass
    print(("UPSCALED: " if rc==0 and out.is_file() else "FAILED upscale rc=%d "%rc)+str(out))
    return rc

def main(argv):
    tier=argv[1] if len(argv)>1 else "fast"
    (storage.path("images")).mkdir(exist_ok=True); (storage.path("logs")).mkdir(exist_ok=True)
    ts=datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    log=storage.path("logs")/("image-%s.log"%ts)
    sd=frw.find_sd_cli()
    if sd and not os.environ.get("IMAGE_DRY_RUN"): sd=frw.stage_exe(sd)
    if tier=="upscale":
        if len(argv)<3 or not Path(argv[2]).is_file():
            print("Usage: run-image-win.py upscale <input.png> [output.png] [factor]"); return 2
        inp=Path(argv[2]); factor=int(argv[4]) if len(argv)>4 else int(os.environ.get("IMAGE_UPSCALE_FACTOR","4"))
        out=storage.host_output(argv[3], ROOT) if len(argv)>3 else storage.path("images")/(inp.stem+"-%dx.png"%factor)
        if not sd and not os.environ.get("IMAGE_DRY_RUN"):
            print("FAILED: Windows sd-cli.exe missing. Build sd-cpp-windows or set AI_SD_CLI."); return 1
        rc=upscale(sd or Path("sd-cli.exe"),inp,out,factor,log)
        print("DONE:" if rc==0 else "FAILED rc=%d"%rc, out); return rc
    if tier not in TIERS:
        print("Usage: run-image-win.py <max|balanced|fast|chroma|lustify|pixelwave|bigasp|pony> \"prompt\" [W] [H] [steps]"); return 2
    prompt=argv[2] if len(argv)>2 else "a photorealistic portrait, natural light"
    W=argv[3] if len(argv)>3 else "1024"; H=argv[4] if len(argv)>4 else "1024"
    steps=argv[5] if len(argv)>5 else str(TIERS[tier][0])
    out=storage.path("images")/("%s-%s.png"%(tier,ts))
    print("Tier: %s Size: %sx%s Output: %s"%(tier,W,H,out)); print("LOG:",log)
    if not sd and not os.environ.get("IMAGE_DRY_RUN"):
        print("FAILED: Windows sd-cli.exe missing. Put it in runtime/sd-cpp-win/ or set AI_SD_CLI. Linux sd-cli cannot run on Windows.")
        return 1
    args=absolutize(TIERS[tier][1])+["-p",prompt,"-n",os.environ.get("IMAGE_NEGATIVE","bad hands, bad anatomy, ugly, deformed, blurry"),
          "-W",W,"-H",H,"--steps",steps]+COMMON
    if os.environ.get("IMAGE_SEED"):
        args+=["--seed",os.environ["IMAGE_SEED"]]
    args+=["-o",str(out)]
    rc=run_sd(sd or Path("sd-cli.exe"),args,log)
    if rc==0 and os.environ.get("IMAGE_UPSCALE")=="1":
        factor=int(os.environ.get("IMAGE_UPSCALE_FACTOR","4"))
        return upscale(sd,out,out.with_name(out.stem+"-%dx.png"%factor),factor,log)
    print("DONE:" if (rc==0 and (out.is_file() or os.environ.get("IMAGE_DRY_RUN"))) else "FAILED rc=%d"%rc, out)
    return rc

if __name__=="__main__":
    sys.exit(main(sys.argv))
