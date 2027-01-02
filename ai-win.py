#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
# Windows 10/11 parity menu: same graphic TUI, language, setup wizard as Linux ./ai
import hashlib, json, os, shutil, subprocess, sys
from pathlib import Path
import portable_runtime as port
import memory_cap
import local_storage as storage
import model_admin as admin
import ui_text
ROOT=Path(__file__).resolve().parent
PORTABLE=(ROOT/"config/portable.json").is_file()
try:
    import msvcrt
except ImportError:
    msvcrt=None
TEXT=[("Qwen3.6-35B-A3B","35B / 3B active   Q4_K_M","fast"),("Qwen3.8 Flash-Next","Flash-Next        Q3_K_M","balanced"),("Qwen3.5-397B-A17B Opus","397B / 17B active Q3_K_M","max")]
IMG=[("FLUX.1 dev Q5 (max quality, slow)【通用】","20 steps | best quality","max"),("RealVisXL V5 (balanced)【通用】","28 steps | photoreal main","balanced"),("RealVisXL Lightning (fast)【通用】","6 steps | quick draft","fast"),("Chroma1-HD Q8_0【兼容】","40 steps | Chroma","chroma"),("Lustify v10 Krea 2 Turbo INT8【特化】","8 steps | Krea2","lustify"),("PixelWave FLUX.1-schnell 04 Q8_0【通用】","4 steps | FLUX.1","pixelwave"),("bigASP 3 FLUX.2 Klein 9B【特化】","20 steps | FLUX.2","bigasp"),("CyberRealistic Pony v18 CoreShift FP32【特化】","30 steps | Pony","pony")]
ZH={"MENU":"菜单","TEXT MODELS":"文本模型","IMAGE MODELS":"图像模型","IMAGE UPSCALER":"图像放大","Deployment: VERIFIED":"部署状态：校验通过","Storage:":"存储：","free":"可用","total":"总计","READY":"就绪","NOT INSTALLED":"未安装","Exclusive mode (pause NAS services for AI)":"独占模式（暂停 NAS 服务给 AI）","Auto swap (RAM-sized pagefile)":"自动 swap（按内存算 pagefile）","mmap (all text/image/upscale/video models)":"mmap（全部文本/图像/放大/视频模型）","Memory cap (image models max RAM)":"最高内存占用（图像模型）","AUTO":"自动","Stop inference and safely unmount AI disk":"停止推理并安全卸载 AI 分区","Exit menu":"退出菜单","Change launch password":"修改启动密码","First-run setup / dependencies":"首次部署 / 依赖安装","Interface Language":"界面语言","K  Skills (prompt skills for text chat)":"K  Skills（文本对话提示词技能）","C  Compiler resident (small model + skills)":"C  编译器常驻（小模型 + skills）","A  Desktop control (local agent)":"A  桌面控制（本地 agent）",
           "UP/DOWN Navigate  ENTER Select  1-14 Quick select  E/S/M/P/F/L/Q":"↑↓ 选择  回车 确认  1-14 快速选择  E 独占 S swap M mmap P 密码 F 首次部署 L 语言 Q 退出","ON":"开","OFF":"关","NOT SET":"未设置"}
def safe_write_text(p,text):
    # Pengwin/WinFsp: opening an existing partition file with 'w' (truncate)
    # fails with Errno 22. Write a fresh unique temp file, then os.replace
    # over the target (verified on the mount); fall back to r+b in-place
    # write padded with newlines to the old size if replace is refused.
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True)
    data=text.encode("utf-8")
    tmp=None
    for _ in range(20):
        cand=p.with_name(p.name+".tmp-%d-%s"%(os.getpid(),os.urandom(4).hex()))
        if not cand.exists(): tmp=cand; break
    if tmp is not None:
        try:
            with open(str(tmp),"wb") as f: f.write(data); f.flush(); os.fsync(f.fileno())
            os.replace(str(tmp),str(p)); return
        except OSError:
            try: tmp.unlink()
            except Exception: pass
    old=p.stat().st_size if p.exists() else 0
    mode="r+b" if p.exists() else "wb"
    with open(str(p),mode) as f:
        f.seek(0); f.write(data)
        if len(data)<old: f.write(b"\n"*(old-len(data)))
        f.flush(); os.fsync(f.fileno())
def lang():
    try: return json.loads((storage.path("memory/settings.json")).read_text(encoding="utf-8")).get("ui","zh")
    except Exception: return "zh"
def save_lang(v):
    p=storage.path("memory/settings.json"); p.parent.mkdir(exist_ok=True)
    d={}
    try: d=json.loads(p.read_text(encoding="utf-8"))
    except Exception: pass
    d["ui"]=v; safe_write_text(p,json.dumps(d,ensure_ascii=False))
ZH.update({"UNVERIFIED":"未验证","SIZE MISMATCH":"大小不符","HASH MISMATCH":"哈希不符","DOWNLOADING":"下载中","Deployment: NOT VERIFIED":"部署状态：未验证","Deployment: PARTIAL - see model states":"部署状态：部分完成 - 见模型状态","DEPLOYED MODELS":"已部署模型","No models deployed yet - use D to deploy a model":"尚未部署模型 - 按 D 部署新模型","Deployment: PORTABLE (deployed models only)":"部署状态：便携版（仅已部署模型）","Stop inference":"停止推理","CUSTOM MODELS":"已部署模型","VIDEO MODELS":"视频模型","OTHER MODELS":"其他模型"})
ZH.update({"Import host storage ZIP":"导入主机数据 ZIP", "Export host storage ZIP":"导出主机数据 ZIP",
           "Deploy new model":"部署新模型", "Delete model":"删除模型", "K  Skills (prompt skills for text chat)":"K  Skills（文本对话提示词技能）","C  Compiler resident (small model + skills)":"C  编译器常驻（小模型 + skills）",
           "UP/DOWN Navigate  ENTER Select":"↑↓ 选择  回车 确认","Quick select":"快速选择","D Deploy  R Delete  E/S/M/G/K/C/A  P/F/L/I/X/Q":"D 部署  R 删除  E 独占 S swap M mmap G 内存上限 K Skills C 编译器常驻 A 桌面控制  P 密码 F 首次部署 L 语言 I 导入 X 导出 Q 退出"})
def builtin_key(i):
    return TEXT[i][2] if i<3 else 'image:'+IMG[i-3][2] if i<11 else 'upscale'
def visible_indices(): return [] if PORTABLE else [i for i in range(12) if admin.visible(builtin_key(i))]
# Built-in component files with exact sizes (mirrors the Linux menu).
# READY requires every component present at exact size AND verified
# against a trusted expected SHA256 in config/model-integrity-manifest.json
# (NOT config/model-manifest.json: that path is firstrun's deployment
# list of built-in text models, a JSON list; shipping a dict there
# breaks first install)
# (shipped/reviewed separately; never generated from the files on
# disk). --verify-models hashes files, compares with the manifest,
# and records the outcome in config/model-verification.json. With no
# manifest entry a file can only be UNVERIFIED (fingerprint recorded
# at most), however the record was produced; a hash that disagrees
# with the manifest is HASH MISMATCH and refuses launch.
_COMMON=[("models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf",3293271232),
         ("models/flux1-dev/clip_l.safetensors",246144152),
         ("models/flux1-dev/ae.safetensors",335304388)]
BUILTIN_FILES={
 "fast":[("models/qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf",21166757664)],
 "balanced":[("models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf",94137093632)],
 "max":[("models/qwen35-397b/Qwen3.5-397B-A17B-Opus-4.6-Reasoning-Uncensored-Q3_K_M.gguf",189510738752)],
 "image:max":[("models/flux1-dev/flux1-dev-Q5_K_S.gguf",8285267232)]+_COMMON,
 "image:balanced":[("models/realvisxl-v5/RealVisXL_V5.0_fp16.safetensors",6938065488)],
 "image:fast":[("models/realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors",6938065512)],
 "image:chroma":[("models/chroma1-hd/Chroma1-HD-Q8_0.gguf",9735409824),_COMMON[0],_COMMON[2]],
 "image:lustify":[("models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors",14135121080,13148974712),
                  ("models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf",4280406144),
                  ("models/lustify/wan_2.1_vae.safetensors",253815318)],
 "image:pixelwave":[("models/pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf",12701058080)]+_COMMON,
 "image:bigasp":[("models/bigasp-3/3fph2juh_flux2klein9b.safetensors",18157185168),
                 ("models/bigasp-3/Qwen3-8B-Q8_0.gguf",8709519168),
                 ("models/bigasp-3/flux2-vae.safetensors",336211292)],
 "image:pony":[("models/cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors",13875718752)],
 "upscale":[("models/upscaler/4x-UltraSharp.pth",66961958)],
}
def _json_dict(path):
    try:
        data=json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data,dict) else {}
    except Exception:
        return {}
def _verification_records(root):
    return _json_dict(root/"config/model-verification.json")
def _trusted_manifest(root):
    # {rel: {"size": int, "sha256": hex}}, {rel: hex}, or
    # {rel: [entry, ...]} when one path has several legitimate
    # versions distinguished by size/revision. Returns
    # {rel: [{"size": int|None, "sha256": hex}, ...]}. Only entries
    # with a well-formed sha256 count as trusted expectations.
    out={}
    for rel,entry in _json_dict(root/"config/model-integrity-manifest.json").items():
        for item in (entry if isinstance(entry,list) else [entry]):
            sha=item.get("sha256") if isinstance(item,dict) else item
            if isinstance(sha,str) and len(sha)==64 and all(c in "0123456789abcdefABCDEF" for c in sha):
                out.setdefault(rel,[]).append(
                    {"sha256":sha.lower(),
                     "size":item.get("size") if isinstance(item,dict) else None})
    return out
def _manifest_entry(manifest,rel,size):
    # Trusted entry for this exact version, or None when the manifest
    # has no entry for this size (another legitimate version at the
    # same path is UNVERIFIED, never HASH MISMATCH).
    for entry in manifest.get(rel,[]):
        if entry["size"] is None or entry["size"]==size:
            return entry
    return None
def builtin_state(key,root=None):
    root=ROOT if root is None else Path(root)
    records=_verification_records(root); manifest=_trusted_manifest(root)
    unverified=False
    for spec in BUILTIN_FILES.get(key,[]):
        rel,sizes=spec[0],spec[1:]
        path=root/rel
        if not path.is_file():
            part=Path(str(path)+".part")
            if part.is_file() and sizes[0]:
                return "DOWNLOADING %d%%"%(part.stat().st_size*100//sizes[0])
            return "NOT INSTALLED"
        st=path.stat()
        if st.st_size not in sizes:
            return "SIZE MISMATCH"
        expected=_manifest_entry(manifest,rel,st.st_size)
        if expected is None:
            unverified=True; continue
        rec=records.get(rel)
        if not (isinstance(rec,dict) and rec.get("size")==st.st_size
                and rec.get("mtime_ns")==st.st_mtime_ns
                and isinstance(rec.get("sha256"),str)):
            unverified=True; continue
        if rec["sha256"].lower()!=expected["sha256"]:
            return "HASH MISMATCH"
    return "UNVERIFIED" if unverified else "READY"
def deployment_state(root=None):
    root=ROOT if root is None else Path(root)
    marker=False
    try:
        marker=any(ln.strip()=="DEPLOYMENT_VERIFIED"
                   for ln in (root/"REPORT.md").read_text(encoding="utf-8",errors="replace").splitlines())
    except OSError:
        pass
    if not marker:
        return "NOT VERIFIED"
    keys=[builtin_key(i) for i in range(12) if admin.visible(builtin_key(i))]
    if keys and all(builtin_state(k,root)=="READY" for k in keys):
        return "VERIFIED"
    return "PARTIAL - see model states"
def verify_models(root=None):
    # Explicit, opt-in full SHA256 pass over built-in files present at
    # exact size, compared against the trusted manifest. A file with
    # no manifest entry only gets its fingerprint recorded (state
    # stays UNVERIFIED); a disagreement is HASH MISMATCH, recorded as
    # such, and makes the command fail.
    root=ROOT if root is None else Path(root)
    records=_verification_records(root); manifest=_trusted_manifest(root)
    verified=fingerprinted=mismatch=skipped=0; seen=set()
    for key,specs in BUILTIN_FILES.items():
        for spec in specs:
            rel,sizes=spec[0],spec[1:]
            if rel in seen: continue
            seen.add(rel); path=root/rel
            if not path.is_file() or path.stat().st_size not in sizes:
                print("skip (missing/size):",rel); skipped+=1; continue
            print("hashing",rel,"...",flush=True)
            h=hashlib.sha256()
            with open(path,"rb") as f:
                for block in iter(lambda:f.read(8*1024*1024),b""): h.update(block)
            st=path.stat(); digest=h.hexdigest()
            records[rel]={"size":st.st_size,"mtime_ns":st.st_mtime_ns,"sha256":digest}
            expected=_manifest_entry(manifest,rel,st.st_size)
            if expected is None:
                print("fingerprint only (no trusted manifest entry for this size):",rel)
                fingerprinted+=1
            elif digest!=expected["sha256"]:
                print("HASH MISMATCH:",rel); mismatch+=1
            else:
                print("verified against manifest:",rel); verified+=1
    safe_write_text(root/"config/model-verification.json",
                    json.dumps(records,ensure_ascii=False,indent=2)+"\n")
    print("verified %d, fingerprint-only %d, HASH MISMATCH %d, skipped %d"
          %(verified,fingerprinted,mismatch,skipped))
    if mismatch: return 1
    return 0 if verified+fingerprinted else 1
def model_entries():
    # Dynamic sections: every deployed model goes to its own category,
    # no fixed slots. Returns [(sel,kind,name,detail,state)] in display
    # order; sel keeps legacy ids (builtin 0-11, custom 27+j).
    rows=custom_rows(); vis=set(visible_indices()); out=[]
    def customs(kind):
        out=[]
        for j,row in enumerate(rows):
            ident,k,name,state,detail=(list(row)+[""])[:5]
            if k==kind: out.append((27+j,kind,name,detail or kind,state))
        return out
    if not PORTABLE:
        out+=[(i,"text",TEXT[i][0],TEXT[i][1],builtin_state(builtin_key(i))) for i in range(3) if i in vis]
    out+=customs("text")
    if not PORTABLE:
        out+=[(j+3,"image",IMG[j][0],IMG[j][1],builtin_state(builtin_key(j+3))) for j in range(8) if j+3 in vis]
    out+=customs("image")
    out+=customs("video")
    if not PORTABLE and 11 in vis:
        out+=[(11,"upscale","Image upscaler 4x-UltraSharp (single / batch)","",builtin_state("upscale"))]
    out+=customs("upscale")
    out+=[(27+j,k,name,detail or k,state) for j,row in enumerate(rows)
          for ident,k,name,state,detail in [(list(row)+[""])[:5]]
          if k not in ("text","image","video","upscale")]
    return out
def t(s):
    if lang()!="zh": return s
    for k in sorted(ZH,key=len,reverse=True): s=s.replace(k,ZH[k])
    return s
def _w(c): return ui_text.char_width(c)
def clip(s,n):
    # Single line, display-width aware, visible ellipsis when truncated.
    return ui_text.clip_ellipsis(s,n)
def pad(s,n=None):
    return ui_text.pad(s,ui_text.menu_inner_width() if n is None else n)
def row(s=""):
    # Wrap long rows inside the box (hanging indent); never truncate.
    inner=ui_text.menu_inner_width()
    for text in ui_text.box_lines(t(s),inner): print("| "+text+" |")
def line(): print("+"+"-"*(ui_text.menu_inner_width()+2)+"+")
def settings(): return port.settings()
SETUP_DONE=Path(os.environ.get("LOCALAPPDATA",str(Path.home())))/"ai-win-runtime/setup-done"
def mark_setup_done():
    try: SETUP_DONE.parent.mkdir(parents=True,exist_ok=True); SETUP_DONE.touch(exist_ok=True)
    except Exception: pass
def setup_done():
    # Per-computer marker: firstrun already completed on THIS machine, so
    # the shortcut/menu opens straight into the menu (no wizard again).
    # Legacy machines: a desktop "AI Menu" shortcut only exists if firstrun
    # already ran and installed it, so treat it as done and backfill marker.
    if SETUP_DONE.exists(): return True
    cands=[Path.home()/"Desktop"]
    for v in ("USERPROFILE","OneDrive","OneDriveConsumer","OneDriveCommercial"):
        if os.environ.get(v): cands.append(Path(os.environ[v])/"Desktop")
    for d in cands:
        try:
            if (d/"AI Menu.lnk").exists(): mark_setup_done(); return True
        except Exception: pass
    return False
def pw_state():
    p=storage.path("config/password.json")
    if not p.exists(): return "NOT SET"
    try: return "ON" if json.loads(p.read_text()).get("enabled") else "OFF"
    except Exception: return "OFF"
def run(args,env=None): return subprocess.call([sys.executable,"-B"]+args,env=env)
def firstrun(*a): return run([str(ROOT/"firstrun-win.py")]+list(a))
def wizard():
    # Existing default localai first: wait for y/n before the install UI.
    answer=storage.prompt_existing_default()
    # Parity with Linux setup.sh wizard: language, shortcut, UTF-8, font, deps, hardware
    cur=lang(); idx=0
    labels=[("Install desktop shortcut (portable menu)" if PORTABLE else "Install desktop shortcut (auto-mount + menu)"),"Enable UTF-8 (PYTHONUTF8, current user)","Install offline Chinese monospace font for this user",("Install runtime dependencies: chafa/wheels (network may be needed)" if PORTABLE else "Install runtime dependencies: WinFsp/Pengwin/chafa (network/admin may be needed)"),"Record local hardware information","Set RAM-sized pagefile (admin/UAC, restart required)",f"Change storage location (current: {storage.storage_dir()}, default: {storage.resolve_storage()})"]
    checks=[1,1,1,1,1,1,1 if answer=="new" else 0]
    while True:
        os.system("cls")
        print("FIRST-RUN SETUP\n")
        print(("> " if idx==0 else "  ")+f"Interface Language: {'Chinese (Default)' if cur=='zh' else 'English'}")
        cols=shutil.get_terminal_size((80,24)).columns
        for i,l in enumerate(labels,1):
            for text in ui_text.wrap_text(("> " if idx==i else "  ")+("[x] " if checks[i-1] else "[ ] ")+l,max(20,cols-1),subsequent_indent="      "): print(text)
        print("\nUp/Down: Move   Space: Toggle   Enter: Apply   S: Skip   Esc: Exit")
        k=read_key()
        if k=="up": idx=(idx+7)%8
        elif k=="down": idx=(idx+1)%8
        elif k==" ": 
            if idx==0: cur="en" if cur=="zh" else "zh"
            else: checks[idx-1]=1-checks[idx-1]
        elif k in ("s","S"): break
        elif k=="esc": return False
        elif k=="enter": break
    if answer=="new":
        # Declined default files: always create/choose a fresh location,
        # even if the checkbox was toggled off in the install UI.
        storage.choose_new_storage()
    elif checks[6]:
        entered=input("Parent folder (localai will be created): ").strip()
        if entered: storage.configure(parent=entered)
        else: storage.configure()
    else:
        storage.configure(storage_dir_arg=str(storage.storage_dir()))
    print("Resolved host storage:", storage.storage_dir())
    save_lang(cur)
    steps=[]
    if checks[3]: steps.append(("dependencies",firstrun("--download-deps")))
    if checks[0]: steps.append(("shortcut",firstrun("--install-shortcut")))
    if checks[1]: steps.append(("utf8",firstrun("--enable-utf8")))
    if checks[2]: steps.append(("font",firstrun("--install-font")))
    if checks[4]: steps.append(("hardware",firstrun("--record-hardware")))
    if checks[5]: steps.append(("pagefile",firstrun("--apply-pagefile")))
    steps.append(("full-check",firstrun("--full","--no-shortcut-prompt")))
    bad=[n for n,rc in steps if rc!=0]
    print("SETUP RESULT:", "OK" if not bad else "INCOMPLETE: "+", ".join(bad)+" (see prompts above)")
    if not (storage.path("config/password.json")).exists(): firstrun("--password-set","--first")
    input("Press Enter to continue...")
    mark_setup_done(); return True
def read_key():
    if msvcrt is None:
        s=input("> ").strip(); return s or "enter"
    ch=msvcrt.getwch()
    if ch in ("\x00","\xe0"):
        ch2=msvcrt.getwch()
        return {"H":"up","P":"down"}.get(ch2,"")
    if ch=="\r": return "enter"
    if ch=="\x1b": return "esc"
    return ch
def render(sel,msg=""):
    if sys.stdout.isatty(): os.system("cls" if port.WINDOWS else "clear")
    st=settings(); free=shutil.disk_usage(ROOT)
    rows=custom_rows()
    line(); row("MENU"); line()
    row("Deployment: PORTABLE (deployed models only)" if PORTABLE else "Deployment: "+deployment_state())
    row(f"Storage: {free.free/1e9:.0f}G free / {free.total/1e9:.0f}G total")
    row("Inference: llama.cpp | API 127.0.0.1:8765 | one model"); line()
    entries=model_entries()
    if entries:
        heads={"text":"TEXT MODELS","image":"IMAGE MODELS (stable-diffusion.cpp)","video":"VIDEO MODELS","upscale":"IMAGE UPSCALER"}
        cur=None
        for n,(sel_id,kind,name,detail,state) in enumerate(entries,1):
            if kind!=cur:
                if cur is not None: line()
                row(heads.get(kind,"OTHER MODELS")); cur=kind
            row(("> " if sel==sel_id else "  ")+f"{n}  {name}")
            row(f"      {detail}  |  {state}" if detail else f"      {state}")
        line()
    else:
        row("No models deployed yet - use D to deploy a model"); line()
    swap_label="RAM-sized pagefile" if port.WINDOWS else "system managed"
    items=[(21,"D  Deploy new model")]+([(1000,"R  Delete model")] if (rows or not PORTABLE) else [])+[(12,f"E  Exclusive mode (pause NAS services for AI)  |  OFF"),(17,f"S  Auto swap ({swap_label})  |  {'ON' if st.get('auto_swap',True) else 'OFF'}"),(18,f"M  mmap (all text/image/upscale/video models)  |  {'ON' if st.get('mmap',True) else 'OFF'}"),(25,f"G  Memory cap (image models max RAM)  |  {memory_cap.format_cap(memory_cap.load_cap_gb())}"),(26,"K  Skills (prompt skills for text chat)"),(1001,"C  Compiler resident (small model + skills)"),(1002,"A  Desktop control (local agent)"),(13,"13  Stop inference" if PORTABLE else "13  Stop inference and safely unmount AI disk"),(19,"F  First-run setup / dependencies"),(20,f"L  Interface Language  |  {'Chinese' if lang()=='zh' else 'English'}"),(23,"I  Import host storage ZIP"),(24,"X  Export host storage ZIP"),(15,"Q  Exit menu"),(16,f"P  Change launch password  |  {pw_state()}")]
    for i,s in items: row(("> " if sel==i else "  ")+s)
    qn=len(model_entries())
    line(); row(f"UP/DOWN Navigate  ENTER Select" + (f"  1-{qn} Quick select" if qn else "")); row("D Deploy  R Delete  E/S/M/G/K/C/A  P/F/L/I/X/Q"); line()
    if msg:
        print()
        for text in ui_text.wrap_text(t(msg),max(20,ui_text.terminal_columns()-1)): print(text)
    return [i for i,_ in items]
def custom_rows():
    p=subprocess.run([sys.executable,"-B",str(ROOT/"deploy-model.py"),"--list"],capture_output=True,text=True)
    if p.returncode:
        return []
    rows=[(line.split("\t",4)+[""])[:5] for line in p.stdout.splitlines() if line.count("\t")>=3]
    if PORTABLE:
        rank={"text":0,"image":1,"upscale":2,"video":3}
        rows.sort(key=lambda r: rank.get(r[1],4))
    return rows

def custom_action(sel):
    rows=custom_rows()
    idx=sel-27
    if not 0<=idx<len(rows): return 0
    ident,kind,name,state=rows[idx][:4]
    if state!="READY":
        print("Model is not installed or failed verification:",name)
        print("Press D and deploy the same display name again to download/copy it."); input("Enter..."); return 1
    if kind=="text": return run([str(ROOT/"chat.py"),"custom:"+ident])
    if kind=="image": return run([str(ROOT/"image_chat.py"),"custom:"+ident])
    if kind=="upscale": return run([str(ROOT/"upscale_chat.py")],env=dict(os.environ,AI_CUSTOM_UPSCALE_ID=ident))
    if kind=="video": return run([str(ROOT/"deploy-model.py"),"--launch",ident])
    print("This model type has no launch engine. Re-register with a supported type.")
    input("Enter..."); return 2

def act(sel):
    if sel==1000: return admin.interactive(lang())
    if sel==1001:
        import instruction_compiler; instruction_compiler.interactive(lang()); return 0
    if sel==1002:
        import desktop_agent; desktop_agent.interactive(lang()); return 0
    if sel==26:
        import skills as skillmod; skillmod.interactive(lang()); return 0
    if sel>=27: return custom_action(sel)
    if sel==23: return storage.interactive("import",lang())
    if sel==24: return storage.interactive("export",lang())
    if sel==21: return run([str(ROOT/"deploy-model.py"),"--lang",lang()])
    if PORTABLE and sel<12: return 2
    if sel<12 and not admin.visible(builtin_key(sel)): return 2
    if sel<12:
        state=builtin_state(builtin_key(sel))
        if state not in ("READY","UNVERIFIED"):
            print("Model is not installed or incomplete:",state)
            print("Complete the installation/download before launching."); input("Enter..."); return 1
    if sel<3: return run([str(ROOT/"chat.py"),TEXT[sel][2]])
    if sel<11: return run([str(ROOT/"image_chat.py"),IMG[sel-3][2]])
    if sel==11: return run([str(ROOT/"upscale_chat.py")])
    if sel==12: print(t("Exclusive mode is NAS/Linux only; on Windows close heavy apps manually.")); input("Enter..."); return 0
    if sel==17:
        v="off" if settings().get("auto_swap",True) else "on"; firstrun("--set-auto-swap",v)
        if v=="on": firstrun("--apply-pagefile")
        return 0
    if sel==18:
        v="off" if settings().get("mmap",True) else "on"; return firstrun("--set-mmap",v)
    if sel==25:
        memory_cap.interactive_choose(lang()); input("Enter..."); return 0
    if sel==13: print("No inference is running from the menu." if PORTABLE else "Close menu, then stop Pengwin to unmount."); input("Enter..."); return 0
    if sel==19: wizard(); return 0
    if sel==20: save_lang("en" if lang()=="zh" else "zh"); return 0
    if sel==16: return firstrun("--password-set")
    return 0
def main():
    if "--verify-models" in sys.argv: return verify_models()
    if "--preview" in sys.argv: render(model_entries()[0][0] if model_entries() else 21); return 0
    if "--dry-run-launch" in sys.argv:
        for i in visible_indices():
            script="chat.py" if i<3 else "image_chat.py" if i<11 else "upscale_chat.py"
            key=TEXT[i][2] if i<3 else IMG[i-3][2] if i<11 else ""
            print("%d -> %s %s"%(i+1,script,key))
        for ident,kind,name,state,*_ in custom_rows():
            print("custom %s -> %s"%(ident,{"text":"chat.py","image":"image_chat.py","upscale":"upscale_chat.py","video":"deploy-model.py --launch"}.get(kind,"unsupported")))
        return 0
    if "--wizard" in sys.argv: wizard(); return 0
    if (storage.path("config/password.json")).exists():
        if firstrun("--password-gate")!=0: return 1
    if not setup_done():
        wizard()  # marks setup-done on completion; Esc leaves it unset
    if firstrun("--menu-check")!=0: print("First-run check reported problems. Entering menu anyway.")
    order=[e[0] for e in model_entries()]+[21]+([1000] if (custom_rows() or not PORTABLE) else [])+[12,17,18,25,26,1001,1002,13,19,20,16,23,24,15]; pos=0; msg=""
    while True:
        order=[e[0] for e in model_entries()]+[21]+([1000] if (custom_rows() or not PORTABLE) else [])+[12,17,18,25,26,1001,1002,13,19,20,16,23,24,15]
        pos=min(pos,len(order)-1)
        render(order[pos],msg); msg=""
        k=read_key()
        if k=="up": pos=(pos-1)%len(order)
        elif k=="down": pos=(pos+1)%len(order)
        elif k in ("q","Q"): return 0
        elif k in ("d","D"): act(21)
        elif k in ("r","R"): act(1000)
        elif k in ("e","E"): act(12)
        elif k in ("s","S"): act(17)
        elif k in ("m","M"): act(18)
        elif k in ("g","G"): act(25)
        elif k in ("k","K"): act(26)
        elif k in ("c","C"): act(1001)
        elif k in ("a","A"): act(1002)
        elif k in ("p","P"): act(16)
        elif k in ("f","F"): act(19)
        elif k in ("l","L"): act(20)
        elif k in ("i","I"): act(23)
        elif k in ("x","X"): act(24)
        elif k=="enter":
            if order[pos]==15: return 0
            act(order[pos])
        elif k.isdigit():
            # quick select 1-14, read second digit if available quickly via input fallback for 10-14 typed as line in non-tty
            n=int(k)
            if n==1 and msvcrt and msvcrt.kbhit():
                k2=msvcrt.getwch()
                if k2.isdigit(): n=10+int(k2)
            ents=model_entries()
            if 1<=n<=len(ents): act(ents[n-1][0])
if __name__=="__main__": sys.exit(main())

#-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------





















































































































































































































