#!/usr/bin/env python3
"""Live Linux CPU information. Native GGML dispatch stays in each engine."""
import json, os, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FEATURES = ("sse4_1", "sse4_2", "popcnt", "avx", "avx2", "fma", "f16c",
            "bmi1", "bmi2", "avx512f", "avx512bw", "avx512dq", "avx512vl",
            "avx512_vnni", "avx_vnni", "xsave", "aes", "pclmulqdq")
RUNTIMES = ("bmoe-cli-v0.56.0-linux-x86_64", "sd-cpp", "llama")


def baseline(flags):
    if {"avx", "avx2", "fma", "f16c", "bmi1", "bmi2"} <= flags:
        if {"avx512f", "avx512bw", "avx512dq", "avx512vl"} <= flags:
            return "skylakex"
        return "haswell"
    if "avx" in flags:
        return "ivybridge" if "f16c" in flags else "sandybridge"
    return "sse42" if "sse4_2" in flags else "x64"


def detect(cpuinfo=None):
    live = cpuinfo is None
    if live and sys.platform != "linux":
        import platform
        logical = os.cpu_count() or 1
        flags = {k: False for k in FEATURES}
        return dict(cpu_model=platform.processor() or platform.machine(),
                    cpu_cores_visible=logical, cpu_records=logical,
                    cpu_flags_key=flags, cpu_flags_intersection=[],
                    ggml_cpu_variant_expected="native",
                    cpu_threads_recommended=max(1, logical // 2),
                    cpu_thread_source="platform")
    allowed = os.sched_getaffinity(0) if live else None
    if live:
        cpuinfo = Path("/proc/cpuinfo").read_text(errors="replace")
    records = []
    for block in cpuinfo.split("\n\n"):
        fields = {k.strip(): v.strip() for k, v in
                  (line.split(":", 1) for line in block.splitlines() if ":" in line)}
        if not fields:
            continue
        if allowed is not None and int(fields.get("processor", -1)) not in allowed:
            continue
        records.append(fields)
    sets = [set(r.get("flags", "").split()) for r in records]
    flags = set.intersection(*sets) if sets else set()
    logical = max(1, len(records))
    cores = {(r.get("physical id", "0"), r.get("core id")) for r in records}
    physical = len(cores) if records and all(c for _, c in cores) else logical
    threads = min(physical, logical)
    source = "topology"
    if live and "hypervisor" in flags:
        try:
            hint = int(Path("/etc/nasai-host-cores").read_text())
            if hint > 0:
                threads = min(hint, logical, physical)
                source = "guest host hint + affinity"
        except (OSError, ValueError):
            pass
    return dict(cpu_model=records[0].get("model name","unknown") if records else "unknown",
                cpu_cores_visible=logical, cpu_records=len(records),
                cpu_flags_key={k: k in flags for k in FEATURES},
                cpu_flags_intersection=sorted(flags), ggml_cpu_variant_expected=baseline(flags),
                cpu_threads_recommended=threads, cpu_thread_source=source)


def recommended_threads():
    return detect()["cpu_threads_recommended"]


def brief(info):
    label = re.search(r"\b(?:i[3579]-\d+\w*|E3-?\d+\s*v\d+)\b", info["cpu_model"], re.I)
    model = label.group() if label else info["cpu_model"].split(" version")[0][:20]
    on = ",".join(k.upper() for k in ("avx","avx2","fma","f16c","bmi1","bmi2")
                  if info["cpu_flags_key"][k])
    on = on or ("SSE4.2" if info["cpu_flags_key"]["sse4_2"] else "x64")
    return f"{model} | {on} | {info['cpu_cores_visible']} CPU"


def feature_line(info):
    features = info["cpu_flags_key"]
    names = (("sse4_2", "SSE4.2"), ("avx", "AVX"), ("avx2", "AVX2"),
             ("fma", "FMA"), ("f16c", "F16C"), ("bmi1", "BMI1"),
             ("bmi2", "BMI2"))
    return " ".join(name + ("+" if features[key] else "-") for key, name in names)


def runtime_status(engine=None, log=None, english=False):
    info = detect()
    loaded = ""
    try:
        if engine is not None and engine.proc.poll() is None:
            with open(f"/proc/{engine.proc.pid}/maps") as maps:
                for line in maps:
                    match = re.search(r"/libggml-cpu-([\w-]+)\.so\b", line)
                    if match:
                        loaded = match[1]
                        break
        elif log:
            with open(log,"rb") as f:
                m = re.findall(rb"loaded CPU backend from [^\r\n]*?/libggml-cpu-([\w-]+)\.so", f.read(16384))
                if m:
                    loaded = m[-1].decode("ascii")
    except OSError:
        pass
    line = brief(info) + " | " + feature_line(info)
    if loaded:
        desc = ("Last job" if english else "上次任务") if log else ("Loaded" if english else "已加载")
        line += f" | {desc} {loaded}"
    else:
        line += (" | Baseline " if english else " | 预计基础档 ") + info["ggml_cpu_variant_expected"]
    return line


def image_status(log):
    threads = os.getenv("IMAGE_THREADS","")
    if not re.fullmatch("[1-9][0-9]*", threads):
        threads = str(recommended_threads())
    return runtime_status(log=log) + " | 下次图像计算 " + threads + " 线程"


def probe():
    # One loader namespace per bundle: GGML symbols differ between projects.
    scores = {}
    for name in RUNTIMES:
        folder = ROOT/"runtime"/name
        try:
            p = subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),"--score",name],
                               capture_output=True, text=True, timeout=12,
                               env=dict(os.environ, LD_LIBRARY_PATH=str(folder)))
            if p.returncode == 0:
                scores[name] = json.loads(p.stdout)
            else:
                scores[name] = {"error": str(p.returncode)}
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            scores[name] = {"error": str(e)}
    return scores


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--score", choices=RUNTIMES, help=argparse.SUPPRESS)
    for key in ("brief","variant","threads","probe","image","menu","flags"):
        parser.add_argument("--"+key, action="store_true")
    a = parser.parse_args()
    if a.score:
        import ctypes
        values = {}
        for path in sorted((ROOT/"runtime"/a.score).glob("libggml-cpu-*.so")):
            try:
                score = ctypes.CDLL(str(path)).ggml_backend_score()
                if score > 0:
                    values[path.stem.removeprefix("libggml-cpu-")] = score
            except (OSError, AttributeError):
                continue
        print(json.dumps(dict(scores=values, preferred=max(values,key=values.get) if values else None)))
        return
    info = detect()
    if a.variant:
        print(info["ggml_cpu_variant_expected"])
    elif a.threads:
        print(info["cpu_threads_recommended"])
    elif a.image:
        print(info["cpu_threads_recommended"], brief(info), sep="\t")
    elif a.menu:
        features = info["cpu_flags_key"]
        isa = next((label for k,label in (("avx512f","AVX512"),("avx2","AVX2"),
                    ("avx","AVX"),("sse4_2","SSE4.2")) if features[k]),"x64")
        model = brief(info).split(" | ")[0][:18]
        threads = os.getenv("IMAGE_THREADS","")
        if not re.fullmatch("[1-9][0-9]*",threads):
            threads = info["cpu_threads_recommended"]
        print(f"{model} | {isa} | {info['cpu_cores_visible']} CPU | SD:{threads} | LLM:auto")
    elif a.flags:
        print(feature_line(info))
    elif a.brief:
        print(brief(info) + " | ~" + info["ggml_cpu_variant_expected"] + " | SD:" + str(info["cpu_threads_recommended"]) + " LLM:auto")
    else:
        if a.probe:
            info["ggml_probes"] = probe()
        print(json.dumps(info,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
