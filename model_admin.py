#!/usr/bin/env python3
"""Shared model-menu visibility and safe file removal for all three hosts.

Re-register a custom model or run --restore KEY to show it again. A built-in
deleted with files stays excluded from required-model checks until restored.
"""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(os.environ.get('AI_ROOT', Path(__file__).absolute().parent)).absolute()
try:
    import local_storage as _storage
except Exception:
    _storage = None
STATE = ROOT/'config/model-admin.json'
REGISTRY = ROOT/'config/custom-models.json'

# Keys match the existing launch tiers. Companions are listed with each user
# so ownership can be computed without relying on directory names.
COMMON = ['models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf',
          'models/flux1-dev/clip_l.safetensors', 'models/flux1-dev/ae.safetensors']
BUILTINS = {
 'fast': ('Qwen3.6-35B-A3B', ['models/qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf']),
 'balanced': ('Qwen3.8 Flash-Next', ['models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf']),
 'max': ('Qwen3.5-397B-A17B Opus', ['models/qwen35-397b/Qwen3.5-397B-A17B-Opus-4.6-Reasoning-Uncensored-Q3_K_M.gguf']),
 'image:max': ('FLUX.1 dev Q5', ['models/flux1-dev/flux1-dev-Q5_K_S.gguf']+COMMON),
 'image:balanced': ('RealVisXL V5', ['models/realvisxl-v5/RealVisXL_V5.0_fp16.safetensors']),
 'image:fast': ('RealVisXL Lightning', ['models/realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors']),
 'image:chroma': ('Chroma1-HD Q8_0', ['models/chroma1-hd/Chroma1-HD-Q8_0.gguf', COMMON[0], COMMON[2]]),
 'image:lustify': ('Lustify v10 Krea 2 Turbo', ['models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors', 'models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf', 'models/lustify/wan_2.1_vae.safetensors']),
 'image:pixelwave': ('PixelWave FLUX.1-schnell', ['models/pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf']+COMMON),
 'image:bigasp': ('bigASP 3 FLUX.2 Klein', ['models/bigasp-3/3fph2juh_flux2klein9b.safetensors', 'models/bigasp-3/Qwen3-8B-Q8_0.gguf', 'models/bigasp-3/flux2-vae.safetensors']),
 'image:pony': ('CyberRealistic Pony v18', ['models/cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors']),
 'upscale': ('4x-UltraSharp', ['models/upscaler/4x-UltraSharp.pth']),
}

PORTABLE = (ROOT / 'config/portable.json').is_file()
if PORTABLE:
    BUILTINS = {}  # portable copy: menu = deployed models only

def read_json(path, default):
    try: return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError: return default

def write_json(path, value):
    data=(json.dumps(value, ensure_ascii=False, indent=2)+'\n').encode('utf-8')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp=path.with_name(path.name+'.tmp-'+os.urandom(5).hex())
    try:
        with open(tmp,'xb') as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
        assert path.read_bytes()==data
    finally:
        if tmp.exists(): tmp.unlink()

def state(): return read_json(STATE, {'hidden': [], 'deleted': []})
def registry(): return read_json(REGISTRY, [])
def visible(key):
    s=state()
    return key not in s.get('hidden',[]) and key not in s.get('deleted',[])
def required(key): return key not in state().get('deleted',[])
def required_path(rel):
    owners=[key for key,(_,paths) in BUILTINS.items() if rel in paths]
    return not owners or any(required(key) for key in owners)

def custom_key(entry): return 'custom:'+entry['id']
def custom_files(entry):
    files=[entry[k] for k in ('path','t5xxl','clip_l','vae','llm') if entry.get(k)]
    # Multi-file (e.g. video) entries list every component in files[];
    # paths are ROOT-relative, with model-folder-relative accepted too.
    base=entry.get('model_dir') or (str(Path(entry['path']).parent) if entry.get('path') else '')
    for item in entry.get('files') or []:
        value=item.get('path') if isinstance(item,dict) else None
        if not value:
            continue
        p=Path(value)
        if not p.is_absolute() and not (ROOT/p).exists() and p.parts[:1]!=('models',) and base:
            value=str(Path(base)/p)
        if value not in files:
            files.append(value)
    return files

def candidates():
    rows=[(k,name) for k,(name,_) in BUILTINS.items() if visible(k)]
    rows += [(custom_key(e),e.get('name',e['id'])) for e in registry()
             if e.get('add_to_menu',True) and visible(custom_key(e))]
    return rows

def checked_file(value, allow_registered=False):
    # WinFsp sometimes rejects realpath. Check literal absolute components and
    # refuse any symlink in the chain, including the target itself.
    p=Path(value)
    if not p.is_absolute(): p=ROOT/p
    p=Path(os.path.abspath(p))
    base=Path(os.path.abspath(ROOT if allow_registered else ROOT/'models'))
    if os.path.commonpath((str(base),str(p))) != str(base) or p==base:
        raise ValueError('Model file is outside allowed SSD model area: '+str(p))
    cur=ROOT
    for part in p.relative_to(ROOT).parts:
        cur=cur/part
        if cur.is_symlink(): raise ValueError('Symlink model path: '+str(cur))
    return p

def refs(key, custom):
    if key in BUILTINS: return BUILTINS[key][1]
    entry=next((e for e in custom if custom_key(e)==key),None)
    if entry is None: raise ValueError('Unknown model: '+key)
    return custom_files(entry)

def remove(key, delete_files=False):
    locks=[ROOT/'.inference.lock']
    if _storage is not None:
        try: locks.append(_storage.path('config/.inference.lock'))
        except Exception: pass
    for lock in locks:
        if not lock.is_file():
            continue
        # The lock file persists after exit; probe whether it is held.
        try:
            with open(lock,'r+b') as fh:
                try:
                    import fcntl; fcntl.flock(fh, fcntl.LOCK_EX|fcntl.LOCK_NB); fcntl.flock(fh, fcntl.LOCK_UN)
                except ImportError:
                    import msvcrt; msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1); msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            raise RuntimeError('Inference lock is active; stop the model first: '+str(lock))
    s=state(); custom=registry()
    if key not in BUILTINS and not any(custom_key(e)==key for e in custom):
        raise ValueError('Unknown model: '+key)
    if not visible(key): raise ValueError('Model is already hidden: '+key)
    removed=[]; retained=[]
    if delete_files:
        owned=[checked_file(x, key.startswith('custom:')) for x in refs(key,custom)]
        others=[]
        for other in BUILTINS:
            if other!=key and required(other): others.extend((x,False) for x in refs(other,custom))
        for e in custom:
            if custom_key(e)!=key: others.extend((x,True) for x in custom_files(e))
        shared=set()
        for x,allow_registered in others:
            try: shared.add(checked_file(x,allow_registered))
            except ValueError: pass  # an external custom reference cannot own an SSD file
        for p in owned:
            if p in shared:
                retained.append(str(p)); continue
            for cand in (p, p.with_name(p.name+'.part')):
                if cand.exists():
                    if not cand.is_file(): raise ValueError('Model path is not a regular file: '+str(cand))
                    cand.unlink(); removed.append(str(cand))
            # prune now-empty model folders (never above models/)
            parent=p.parent
            while parent!=ROOT/'models' and ROOT/'models' in parent.parents:
                try: parent.rmdir()
                except OSError: break
                parent=parent.parent
        if key.startswith('custom:'):
            write_json(REGISTRY,[e for e in custom if custom_key(e)!=key])
        else:
            s['deleted']=sorted(set(s.get('deleted',[]))|{key})
    s['hidden']=sorted(set(s.get('hidden',[]))|{key})
    write_json(STATE,s)
    return {'removed':removed,'retained_shared':retained}

def restore(key):
    s=state()
    s['hidden']=[x for x in s.get('hidden',[]) if x!=key]
    s['deleted']=[x for x in s.get('deleted',[]) if x!=key]
    write_json(STATE,s)

def interactive(language='en'):
    zh=language=='zh'
    rows=candidates()
    if not rows:
        print('没有可删除的模型。' if zh else 'No models available to delete.'); return 0
    print('删除模型' if zh else 'Delete model')
    for i,(_,name) in enumerate(rows,1): print(f'{i}. {name}')
    value=input('选择编号（回车取消）：' if zh else 'Select number (Enter cancels): ').strip()
    if not value: return 0
    if not value.isdigit() or not 1<=int(value)<=len(rows):
        print('无效选择。' if zh else 'Invalid selection.'); return 2
    key,name=rows[int(value)-1]
    confirm=input((f'确认从菜单删除 {name}？(y/n): ' if zh else f'Confirm removing {name} from menu? (y/n): ')).strip().lower()
    if confirm!='y':
        print('已取消。' if zh else 'Cancelled.'); return 0
    files=input('同时删除模型文件？(y/n): ' if zh else 'Delete model files too? (y/n): ').strip().lower()
    if files not in ('y','n'):
        print('已取消。' if zh else 'Cancelled.'); return 0
    result=remove(key,files=='y')
    print(('已移除菜单项。' if zh else 'Menu entry removed.'))
    for p in result['removed']: print(('已删除文件：' if zh else 'Deleted file: ')+p)
    for p in result['retained_shared']: print(('保留共享文件：' if zh else 'Retained shared file: ')+p)
    return 0

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--visible'); p.add_argument('--required'); p.add_argument('--restore')
    p.add_argument('--list',action='store_true'); p.add_argument('--interactive',action='store_true')
    p.add_argument('--lang',choices=('zh','en'),default='en')
    a=p.parse_args()
    if a.visible: return 0 if visible(a.visible) else 1
    if a.required: return 0 if required(a.required) else 1
    if a.restore: restore(a.restore); return 0
    if a.list:
        for key,name in candidates(): print(key+'\t'+name)
    if a.interactive: return interactive(a.lang)
    return 0

if __name__=='__main__':
    try: sys.exit(main())
    except (KeyboardInterrupt,EOFError):
        print('Cancelled.'); sys.exit(130)
    except (OSError,ValueError,RuntimeError) as exc:
        print('FAILED: '+str(exc),file=sys.stderr); sys.exit(1)
