#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Portable NAS AI full-screen terminal chat. --preview never starts a model."""
import portable_runtime as port
import local_storage as storage
port.ensure_curses()
import curses
import zhui as ui
import file_input
import ui_text
import skills as skillmod
try:
    import instruction_compiler as compiler
    import compiler_ux
except ImportError:
    compiler=None;compiler_ux=None
import nasai as na
import json
import os
import pathlib
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.request
import urllib.error

ROOT = port.ROOT
MODELS = {
    "fast": ("Qwen3.6-35B-A3B", "Fast | Q4_K_M"),
    "balanced": ("Qwen3.8 Flash-Next", "Balanced | Q3_K_M"),
    "max": ("Qwen3.5-397B-A17B Opus", "Maximum | Q3_K_M"),
}
for _e in port.custom_models("text"):
    MODELS["custom:" + _e["id"]] = (_e["name"], "Custom")
KEYS = list(MODELS)
# Engine-independent presets: use a concrete reasoning budget rather than
# model-specific effort strings that some chat templates reject.
EFFORTS = {
    "instant": ("Instant", 0),
    "low": ("Low", 256),
    "medium": ("Medium", 512),
    "high": ("High", 1024),
    "extra high": ("Extra High", 2048),
    "unlimited": ("Unlimited", -1),
}
EFFORT_KEYS = list(EFFORTS)
CONTEXT_DEFAULT = 16384
CONTEXT_CHOICES = (4096, 8192, 16384, 32768, 65536)
ANSWER_RESERVE = 1024

def effort_label(key):
    label,budget=EFFORTS[key]
    return label

def effort_budget_label(key):
    n=EFFORTS[key][1]
    return "No separate cap" if n<0 else "%d reasoning tokens"%n

def generation_budget(level, context, prompt):
    # The only generation ceiling is the remaining model context.
    # Finite reasoning presets reserve some space for the final answer,
    # but the answer itself may use all remaining tokens.
    available=context-prompt
    if available<=0:
        raise ValueError("Context full. Use /clear or /context to increase capacity.")
    requested=EFFORTS[level][1]
    if requested<0:
        return -1,available
    reserve=min(ANSWER_RESERVE,max(1,available//2))
    budget=min(requested,max(0,available-reserve))
    return budget,available
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def api_json(url, timeout=0.6, body=None):
    req=url
    if body is not None:
        req=urllib.request.Request(url,data=json.dumps(body,ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type":"application/json"})
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        detail=e.read().decode('utf-8','replace')[:500]
        raise RuntimeError('HTTP %s %s: %s'%(e.code,url,detail)) from None

def emit(kind, **fields):
    print(json.dumps(dict(kind=kind, **fields), ensure_ascii=False), flush=True)

def api_worker():
    try:
        job = json.load(sys.stdin)
        url = job["url"]
        if not url.startswith("http://127.0.0.1:") or not url.rsplit(":", 1)[-1].isdigit():
            raise ValueError("Expected a local loopback API")
        level=job["think"]
        context=int(api_json(url+"/props",timeout=10)["default_generation_settings"]["n_ctx"])
        if job["task"]=="bench":
            start=time.monotonic()
            result=api_json(url+"/v1/chat/completions",timeout=600,body=dict(model=job["model"],messages=[dict(role="user",content="List integers from 1 to 200 in order.")],think=False,reasoning_budget_tokens=0,temperature=0,max_tokens=128,stream=False))
            elapsed=time.monotonic()-start
            n=int(result["usage"]["completion_tokens"])
            emit("bench",seconds=elapsed,tokens=n,rate=n/elapsed);return
        history=na.prepare(job,context,api_json,emit)
        if history is None:return
        data=dict(model=job["model"],messages=history,think=level!="instant",**job["params"])
        count=api_json(url+"/v1/chat/completions/input_tokens",timeout=60,body=dict(model=data["model"],messages=data["messages"],think=data["think"]))
        prompt=int(count["input_tokens"])
        if context<=0 or prompt<0:
            raise RuntimeError("Invalid context or prompt token count")
        budget,max_tokens=generation_budget(level,context,prompt)
        data.update(reasoning_budget_tokens=budget,max_tokens=max_tokens,stream=True,
                    stream_options={"include_usage":True})
        emit("budget",effort=level,budget=budget,output=max_tokens,context=context,prompt=prompt)
        req = urllib.request.Request(url+"/v1/chat/completions",
                    data=json.dumps(data,ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type":"application/json","Accept":"text/event-stream"})
        started=time.monotonic()
        finished=False
        finish_reason=None
        with OPENER.open(req,timeout=600) as response:
            for raw in response:
                line=raw.decode("utf-8").strip()
                if not line.startswith("data:"): continue
                value=line[5:].strip()
                if value=="[DONE]":
                    finished=True; break
                chunk=json.loads(value)
                if chunk.get("error"): raise RuntimeError(str(chunk["error"]))
                choices=chunk.get("choices") or []
                if choices:
                    delta=choices[0].get("delta") or {}
                    emit("delta",content=delta.get("content") or "",
                         reasoning=delta.get("reasoning_content") or "",
                         reset=bool((chunk.get("bmoe") or {}).get("reset")))
                    if choices[0].get("finish_reason"):
                        finished=True
                        finish_reason=choices[0]["finish_reason"]
                usage=chunk.get("usage") or {}
                if usage.get("completion_tokens"):
                    emit("speed",value=usage["completion_tokens"]/(time.monotonic()-started))
                timing=chunk.get("timings") or {}
                if timing.get("predicted_per_second") is not None:
                    emit("speed",value=timing["predicted_per_second"])
        if not finished: raise RuntimeError("Stream ended before completion")
        emit("done",finish_reason=finish_reason)
    except Exception as exc:
        emit("error",message=str(exc))

def char_width(c):
    if unicodedata.combining(c): return 0
    return 2 if unicodedata.east_asian_width(c) in ("W","F") else 1

def width(s):
    return sum(char_width(c) for c in s)

def clean(s):
    return "".join(" " if c=="\t" else c for c in str(s)
                   if c in "\n\t" or not unicodedata.category(c).startswith("C"))

def clip(s,n):
    out=[]; used=0
    for c in clean(s).replace("\n"," "):
        w=char_width(c)
        if used+w>n: break
        out.append(c); used+=w
    return "".join(out)

def wrapped(text,n):
    return ui_text.wrap_text(clean(text),n)

class IdentityError(RuntimeError):
    """The service on the port is not the selected model."""

class Engine:
    def __init__(self,key,context=CONTEXT_DEFAULT):
        if context not in CONTEXT_CHOICES:
            raise ValueError("Unsupported context size")
        self.key=key;self.requested_context=context;self.context=None
        self.temp=tempfile.TemporaryDirectory(prefix="nasai-chat-")
        self.portfile=pathlib.Path(self.temp.name)/"port"
        self.logpath=storage.path("logs")/("chat-"+key+".log")
        self.logpath.parent.mkdir(parents=True,exist_ok=True)
        self.log=self.logpath.open("ab",buffering=0)
        self.expected_model=port.text_model_path(key)
        try:
            # A healthy service already on 8765 is not ours: never adopt
            # it as this model (wrong-identity fake READY).
            try:
                occupied=api_json("http://127.0.0.1:8765/health",timeout=0.3).get("status")=="ok"
            except Exception:
                occupied=False
            if occupied:
                raise RuntimeError("Port 8765 already serves another model/service; stop it before starting "+key+".")
            cmd=port.text_command(key,context)
            if sys.platform=="linux":cmd+=["--port-file",str(self.portfile)]
            else:port.atomic_text(self.portfile,"8765")
            self.proc=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=self.log,
                stderr=subprocess.STDOUT,cwd=ROOT,**port.popen_session_kwargs())
        except Exception:
            self.log.close(); self.temp.cleanup(); raise
        self.started=time.monotonic()
        self.url=None; self.model=None
    def ready(self):
        rc=self.proc.poll()
        if rc is not None:
            raise RuntimeError("Engine exited (%s). See logs/%s."%(rc,self.logpath.name))
        if time.monotonic()-self.started>1800:
            raise RuntimeError("Model startup timed out. See engine log.")
        try:
            port_no=int(self.portfile.read_text().strip())
            if not 1<=port_no<=65535: return False
            url="http://127.0.0.1:%d"%port_no
            if api_json(url+"/health").get("status")!="ok": return False
            models=api_json(url+"/v1/models").get("data") or []
            if not models or self.proc.poll() is not None: return False
            props=api_json(url+"/props")
            candidates=[m.get("id") for m in models if isinstance(m,dict)]
            candidates += [props.get("model_path"),props.get("model_alias")]
            expected=getattr(self,"expected_model",None) or port.text_model_path(self.key)
            if not port.model_identity_matches(expected,self.key,candidates):
                raise IdentityError(
                    "Port %d serves %r, not the selected model %s; refusing to report READY."
                    % (port_no, candidates[0] if candidates else None,
                       pathlib.Path(expected).name))
            context=int(props["default_generation_settings"]["n_ctx"])
            if context<=0: return False
            if self.proc.poll() is not None: return False
            self.url=url;self.model=models[0]["id"];self.context=context
            return True
        except IdentityError:
            raise
        except (OSError,ValueError,KeyError,RuntimeError,urllib.error.URLError):
            return False
    def stop(self):
        if self.proc.poll() is None:
            port.terminate_group(self.proc)
            try: self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired: return False
        self.log.close(); self.temp.cleanup()
        return True

class Worker:
    def __init__(self,payload):
        self.events=queue.Queue()
        self.proc=subprocess.Popen([sys.executable,str(pathlib.Path(__file__).resolve()),"--api-worker"],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        try:
            self.proc.stdin.write(json.dumps(payload,ensure_ascii=False).encode("utf-8"))
            self.proc.stdin.close()
        except Exception:
            self.cancel();raise
        def reader():
            try:
                for raw in self.proc.stdout:
                    try: self.events.put(json.loads(raw))
                    except ValueError: pass
            finally: self.events.put({"kind":"closed"})
        threading.Thread(target=reader,daemon=True).start()
    def cancel(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill();self.proc.wait(timeout=3)
        if self.proc.stdout: self.proc.stdout.close()

class App:
    def __init__(self,screen,key,preview):
        self.s=screen;self.key=key;self.preview=preview
        self.engine=None;self.worker=None;self.history=[];self.transcript=[]
        self.pending=None;self.answer="";self.reason="";self.speed=None
        self.think="instant";self.effort_pick=0;self.last_budget=None
        self.context=CONTEXT_DEFAULT;self.actual_context=None
        self.context_pick=CONTEXT_CHOICES.index(self.context)
        self.context_from=None
        self.state="PREVIEW" if preview else "OFFLINE"
        self.message="Type a message, or /help."
        self.buf="";self.cursor=0;self.scroll=0;self.popup=None
        self.pending_compiled=None;self.editing_compiled=None;self.compile_queue=queue.Queue()
        self.hist_items=[];self.hist_pick=0;self.hist_scroll=0;self.hist_mode="view"
        self.pick=KEYS.index(key);self.switch_from=None;self.exit_code=None
        self.last_poll=0
        self.preview_temp=__import__("tempfile").TemporaryDirectory(prefix="localai-preview-") if preview else None
        self.lib=na.Library(pathlib.Path(self.preview_temp.name) if preview else storage.path("memory"))
        self.session=na.fresh();self.session["messages"]=self.history
        self.cfg=dict(ui="zh",reply="auto",summary="zh",preset="default",params={},strategy="auto",recall="off",resume="off")
        self.configfile=self.lib.path/"settings.json"
        if self.configfile.exists():self.cfg.update(json.loads(self.configfile.read_text()))
        self.saved_ui=self.cfg["ui"]
        if os.getenv("NASAI_ENGLISH"):self.cfg["ui"]="en"
        self.think=self.cfg.get("think","instant");self.context=self.cfg.get("context",CONTEXT_DEFAULT)
        self.task="";self.after="";self.meter=na.Meter(ROOT);self.monitor=False;self.used=None
        self.host=na.hardware()
        self.profile=self.lib.path/("host-"+__import__("hashlib").sha256(na.dumps(self.host).encode()).hexdigest()[:12])
        na.atomic(self.profile.with_suffix(".json"),na.dumps(self.host).encode())
        self.saved="";self.last_failed=""
        if hasattr(curses,"set_escdelay"):curses.set_escdelay(60)
        self.s.keypad(True);self.s.timeout(100)
        try:sys.stdout.write("\x1b[?2004h");sys.stdout.flush()  # bracketed paste
        except Exception:pass
        try:curses.curs_set(1)
        except curses.error:pass
        self.accent=curses.A_BOLD
        if curses.has_colors():
            try:
                curses.start_color();curses.use_default_colors()
                curses.init_pair(1,curses.COLOR_CYAN,-1)
                self.accent=curses.color_pair(1)|curses.A_BOLD
            except curses.error:pass
        if self.cfg["resume"]=="on" and self.lib.search():self.perform("/load")
        if preview:self.note("Preview mode: simulated replies and switching only.")
        else:self.start(key)
    def tr(self,s):
        return ui.tr(s) if self.cfg["ui"]=="zh" else s
    def name(self,key=None):return MODELS[key or self.key][0]
    def note(self,msg):
        self.transcript.append(("SYSTEM",msg));self.message=msg;self.scroll=0
    def put(self,y,x,text,attr=0,limit=None):
        h,w=self.s.getmaxyx()
        if self.popup and limit is not None or y in (0,1,2) or y>=h-7:text=self.tr(text)
        if 0<=y<h and 0<=x<w-1:
            try:self.s.addstr(y,x,clip(text,min(w-x-1,limit if limit is not None else w)),attr)
            except curses.error:pass
    def render(self):
        h,w=self.s.getmaxyx();self.s.erase()
        if h<12 or w<35:
            self.put(0,0,"Enlarge terminal (35x12 minimum).")
            self.s.refresh();return
        self.put(0,1,"CHAT"+(" [PREVIEW]" if self.preview else ""),self.accent)
        ctx=str(self.actual_context or self.context)
        if self.actual_context and self.actual_context!=self.context:ctx+="/"+str(self.context)
        status=self.state+" | Think: "+effort_label(self.think)+" | Ctx: "+ctx
        self.put(1,1,ui_text.fit_segments([self.name(),self.state,"Think: "+effort_label(self.think),"Ctx: "+ctx],w-2,sep="  |  "),self.accent)
        if self.monitor:
            self.put(2,1,self.meter.read()+" | "+("%.1f tok/s"%self.speed if self.speed is not None else "tok/s N/A")+" | used "+str(self.used if self.used is not None else "N/A"))
        else:self.put(2,1,"-"*(w-3))
        lines=[]
        for role,text in self.transcript:
            for line in wrapped(self.tr(role)+" > "+(self.tr(text) if role=="SYSTEM" else text),w-4):lines.append((line, self.accent if role=="YOU" else curses.A_DIM if role=="SYSTEM" else 0))
            lines.append(("",0))
        if self.pending is not None:
            if self.reason:
                for line in wrapped(self.tr("REASONING")+" > "+self.reason,w-4):lines.append((line,curses.A_DIM))
            for line in wrapped("AI > "+(self.answer or self.tr("Generating...")),w-4):lines.append((line,0))
        msg_lines=ui_text.message_lines(self.tr(self.message),w)
        room=max(1,h-6-len(msg_lines))
        self.scroll=min(self.scroll,max(0,len(lines)-room))
        end=max(0,len(lines)-self.scroll)
        visible=lines[max(0,end-room):end]
        for i,(line,attr) in enumerate(visible):self.put(3+i,1,line,attr)
        for i,line in enumerate(msg_lines):self.put(h-3-len(msg_lines)+i,1,line,curses.A_DIM)
        self.put(h-3,1,"-"*(w-3))
        prefix=self.tr("YOU")+" > "
        self.put(h-2,1,prefix,self.accent)
        available=max(1,w-10)
        start=0
        while width(self.buf[start:self.cursor])>=available and start<self.cursor:start+=1
        shown=clip(self.buf[start:].replace("\n","⏎"),available)
        self.put(h-2,1+width(prefix),shown)
        self.put(h-1,1,"/new  /settings  /mode  /think  /skills  /history  /clear  /back  /help" if w>=72 else "/new  /mode  /skills  /history  /back  /help",curses.A_DIM)
        cy,cx=h-2,min(w-2,1+width(prefix)+width(self.buf[start:self.cursor]))
        if self.popup:
            self.draw_popup(h,w)
            try:curses.curs_set(0)
            except curses.error:pass
        else:
            try:curses.curs_set(2);self.s.move(cy,cx)
            except curses.error:
                try:curses.curs_set(1);self.s.move(cy,cx)
                except curses.error:pass
        self.s.refresh()
        # curs_set alone does not revive a cursor hidden by raw terminal
        # graphics/menu bytes; assert visibility+position every frame.
        if port.RENDER_ONLY:return
        try:
            if self.popup:sys.stdout.buffer.write(b"\x1b[?25l")
            else:sys.stdout.buffer.write(b"\x1b[%d;%dH\x1b[?25h"%(cy+1,cx+1))
            sys.stdout.buffer.flush()
        except Exception:pass

    def hist_roles(self):
        return ("你","AI","系统") if self.cfg["ui"]=="zh" else ("YOU","AI","SYSTEM")
    def history_title(self,item):
        sid,stamp,title=item
        return clip(str(title or "").replace("\n"," "),60)
    def open_history(self,arg="",mode="view"):
        items=self.lib.recent(-1)
        if arg:
            keep=[]
            for item in items:
                try:
                    sess=self.lib.load(item[0])
                    body="\n".join(str(m.get("content","")) for m in sess.get("messages",[]))
                except Exception:
                    body=""
                if arg.lower() in (str(item[2])+"\n"+body).lower():keep.append(item)
            items=keep
        self.hist_items=items;self.hist_pick=0;self.hist_scroll=0;self.hist_mode=mode
        if not self.hist_items:
            self.note("暂无历史记录。" if self.cfg["ui"]=="zh" else "No history.");return
        self.popup="history"
        self.message=(("选择要继续的对话：↑↓ 选择 回车继续 Esc 返回" if mode=="resume"
                       else "历史记录 %d 条：↑↓ 选择 回车查看 r 继续对话 Esc 返回"%len(self.hist_items))
                      if self.cfg["ui"]=="zh" else "History %d: Up/Down Enter view r resume Esc back"%len(self.hist_items))
    def history_detail(self,item):
        you,ai,sysr=self.hist_roles()
        sid,stamp,title=item
        when=time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(stamp)) if stamp else ""
        lines=[(sysr,when+" | "+sid)]
        try:sess=self.lib.load(sid)
        except Exception as exc:
            lines.append((sysr,"读取失败："+str(exc)));return lines
        if sess.get("models"):lines.append((sysr,"模型："+" / ".join(sess["models"])))
        for m in sess.get("messages",[]):
            role={"user":you,"assistant":ai}.get(m.get("role"),sysr)
            lines.append((role,str(m.get("content",""))))
        if sess.get("summary"):lines.append((sysr,"摘要："+str(sess["summary"])))
        if sess.get("final"):lines.append((sysr,"总结："+str(sess["final"])))
        return lines
    def resume_history(self,item):
        self.popup=None
        if self.worker is not None:
            self.message="正在生成，先 /cancel 再继续历史对话。";return
        if self.history:self.save()
        try:sess=self.lib.load(item[0])
        except Exception as exc:
            self.note("继续失败："+str(exc));return
        self.session=sess;self.history=self.session["messages"]
        you,ai,sysr=self.hist_roles()
        self.transcript=[(you if m.get("role")=="user" else ai if m.get("role")=="assistant" else sysr,
                          str(m.get("content",""))) for m in self.history]
        self.last_failed="";self.used=None;self.last_budget=None;self.scroll=0;self.buf="";self.cursor=0
        self.note("已继续历史对话："+self.history_title(item)+"（历史只读，上下文已恢复，输入新消息接着聊，不修改原文）")
        self.message="已恢复上下文，输入消息继续对话"
    def draw_history_popup(self,h,w):
        ww=min(84,w-4);left=(w-ww)//2;top=3
        if self.popup=="history":
            hh=max(7,min(h-4,len(self.hist_items)+5))
            for y in range(hh):self.put(top+y,left," "*ww,curses.A_REVERSE,ww)
            self.put(top,left,"+"+"-"*(ww-2)+"+")
            self.put(top+1,left+2,"历史记录（只读，共 %d 条）  %d/%d"%(len(self.hist_items),self.hist_pick+1,len(self.hist_items)),self.accent,ww-4)
            room=hh-5
            start=min(max(0,self.hist_pick-room+1),max(0,len(self.hist_items)-room))
            for i in range(start,min(len(self.hist_items),start+room)):
                mark="> " if i==self.hist_pick else "  "
                attr=curses.A_REVERSE|curses.A_BOLD if i==self.hist_pick else 0
                self.put(top+2+i-start,left+2,ui_text.pad(ui_text.clip_ellipsis(mark+self.history_title(self.hist_items[i]),ww-4),ww-4),attr,ww-4)
            self.put(top+hh-2,left+2,"↑↓ 选择  回车/r 继续对话  Esc 返回" if self.hist_mode=="resume" else "↑↓ 选择  回车查看内容  r 继续对话  Esc 返回",0,ww-4)
            self.put(top+hh-1,left,"+"+"-"*(ww-2)+"+")
        else:
            item=self.hist_items[self.hist_pick]
            hh=max(9,min(h-4,24))
            for y in range(hh):self.put(top+y,left," "*ww,curses.A_REVERSE,ww)
            self.put(top,left,"+"+"-"*(ww-2)+"+")
            self.put(top+1,left+2,self.history_title(item),self.accent,ww-4)
            you,ai,sysr=self.hist_roles();lines=[]
            for role,text in self.history_detail(item):
                for line in wrapped(role+" > "+text,ww-6):
                    lines.append((line,self.accent if role==you else curses.A_DIM if role==sysr else 0))
                lines.append(("",0))
            room=hh-5
            self.hist_scroll=min(self.hist_scroll,max(0,len(lines)-room))
            for i,(line,attr) in enumerate(lines[self.hist_scroll:self.hist_scroll+room]):
                self.put(top+2+i,left+2,line,attr,ww-4)
            self.put(top+hh-2,left+2,"PgUp/PgDn 滚动  r 继续对话  Esc 返回列表（只读）",0,ww-4)
            self.put(top+hh-1,left,"+"+"-"*(ww-2)+"+")
    def history_keypress(self,k):
        if self.popup=="history":
            if k==curses.KEY_UP:self.hist_pick=(self.hist_pick-1)%len(self.hist_items)
            elif k==curses.KEY_DOWN:self.hist_pick=(self.hist_pick+1)%len(self.hist_items)
            elif k in ("\n","\r",curses.KEY_ENTER):
                if self.hist_mode=="resume":self.resume_history(self.hist_items[self.hist_pick])
                else:
                    self.popup="history_detail";self.hist_scroll=0;self.message="r 继续对话 | Esc 返回历史列表"
            elif isinstance(k,str) and k.lower()=="r":self.resume_history(self.hist_items[self.hist_pick])
            elif k=="\x1b":self.popup=None;self.message="已返回。"
            return True
        if self.popup=="history_detail":
            page=max(1,self.s.getmaxyx()[0]-10)
            if k=="\x1b":
                self.popup="history"
                self.message="历史记录 %d 条：↑↓ 选择 回车查看 r 继续对话 Esc 返回"%len(self.hist_items)
            elif isinstance(k,str) and k.lower()=="r":self.resume_history(self.hist_items[self.hist_pick])
            elif k==curses.KEY_PPAGE:self.hist_scroll=max(0,self.hist_scroll-page)
            elif k==curses.KEY_NPAGE:self.hist_scroll+=page
            elif k==curses.KEY_UP:self.hist_scroll=max(0,self.hist_scroll-1)
            elif k==curses.KEY_DOWN:self.hist_scroll+=1
            return True
        return False
    def draw_popup(self,h,w):
        if self.popup in ("history","history_detail"):
            self.draw_history_popup(h,w);return
        if self.popup=="settings":
            rows=self.options()
            ww=min(78,w-4);hh=min(h-2,len(rows)+4);top=(h-hh)//2;left=(w-ww)//2
            for y in range(hh):self.put(top+y,left," "*ww,curses.A_REVERSE,ww)
            self.put(top,left+1,"SETTINGS    Up/Down   Enter edit   Esc close",self.accent,ww-2)
            start=max(0,self.sel-(hh-4))
            for i,(label,cmd) in enumerate(rows[start:start+hh-3],start):
                self.put(top+1+i-start,left+1,("> " if i==self.sel else "  ")+label,curses.A_BOLD if self.sel==i else curses.A_REVERSE,ww-2)
            self.put(top+hh-1,left+1,"Auto summary 80% -> 30% | Hardware auto",0,ww-2)
        elif self.popup=="mode":
            ww=min(70,w-4);hh=9;top=max(1,(h-hh)//2);left=(w-ww)//2
            for y in range(hh):self.put(top+y,left," "*ww,curses.A_REVERSE,ww)
            self.put(top,left,"+"+"-"*(ww-2)+"+")
            self.put(top+1,left+2,"SELECT MODEL  /mode",self.accent,ww-4)
            for i,key in enumerate(KEYS):
                mark="> " if i==self.pick else "  "
                current=" [CURRENT]" if key==self.key else ""
                attr=curses.A_REVERSE|curses.A_BOLD if i==self.pick else 0
                self.put(top+2+i,left+2,ui_text.pad(ui_text.clip_ellipsis(mark+str(i+1)+" "+self.name(key)+current,ww-4),ww-4),attr,ww-4)
            self.put(top+6,left+2,"UP/DOWN  ENTER Switch  ESC Cancel",0,ww-4)
            self.put(top+7,left+2,"History is preserved. Old model stops first.",0,ww-4)
            self.put(top+8,left,"+"+"-"*(ww-2)+"+")
        elif self.popup=="think":
            ww=min(72,w-4);hh=11;top=max(0,(h-hh)//2);left=(w-ww)//2
            for y in range(hh):self.put(top+y,left," "*ww,curses.A_REVERSE,ww)
            self.put(top,left,"+"+"-"*(ww-2)+"+")
            self.put(top+1,left+2,"SELECT THINKING EFFORT  /think",self.accent,ww-4)
            for i,key in enumerate(EFFORT_KEYS):
                mark="> " if i==self.effort_pick else "  "
                current=" [CURRENT]" if key==self.think else ""
                attr=curses.A_REVERSE|curses.A_BOLD if i==self.effort_pick else 0
                label=mark+str(i+1)+" "+effort_label(key)+" | "+effort_budget_label(key)+current
                self.put(top+2+i,left+2,ui_text.pad(ui_text.clip_ellipsis(label,ww-4),ww-4),attr,ww-4)
            self.put(top+8,left+2,"UP/DOWN  ENTER Select  ESC Cancel",0,ww-4)
            self.put(top+9,left+2,"Next replies; limited by remaining context.",0,ww-4)
            self.put(top+10,left,"+"+"-"*(ww-2)+"+")
        elif self.popup=="context":
            ww=min(72,w-4);hh=11;top=max(0,(h-hh)//2);left=(w-ww)//2
            for y in range(hh):self.put(top+y,left," "*ww,curses.A_REVERSE,ww)
            self.put(top,left,"+"+"-"*(ww-2)+"+")
            self.put(top+1,left+2,"SELECT CONTEXT CAPACITY  /context",self.accent,ww-4)
            for i,n in enumerate(CONTEXT_CHOICES):
                mark="> " if i==self.context_pick else "  "
                current=" [CURRENT]" if n==self.context else ""
                default=" [DEFAULT]" if n==CONTEXT_DEFAULT else ""
                attr=curses.A_REVERSE|curses.A_BOLD if i==self.context_pick else 0
                label=mark+str(i+1)+" "+format(n,",")+" tokens ("+str(n//1024)+"K)"+default+current
                self.put(top+2+i,left+2,ui_text.pad(ui_text.clip_ellipsis(label,ww-4),ww-4),attr,ww-4)
            self.put(top+7,left+2,"UP/DOWN  ENTER Apply  ESC Cancel",0,ww-4)
            self.put(top+8,left+2,"Reloads the current model; keeps chat history.",0,ww-4)
            self.put(top+9,left+2,"Larger context may require more RAM.",0,ww-4)
            self.put(top+10,left,"+"+"-"*(ww-2)+"+")
    def start(self,key,previous=None,context_previous=None):
        self.key=key;self.switch_from=previous;self.context_from=context_previous
        self.speed=None;self.last_budget=None;self.actual_context=None
        self.state="LOADING";self.message="Starting "+self.name()+" | context "+str(self.context)+"...";self.render()
        try:self.engine=Engine(key,self.context)
        except Exception as exc:self.engine=None;self.state="OFFLINE";self.note("Start failed: "+str(exc))
    def cancel(self,notice=True):
        if self.worker is not None:
            if self.pending:self.last_failed=self.pending
            self.worker.cancel();self.worker=None;self.after="";self.task=""
            if notice:self.message="Cancelled. Saved turns retained."
        if self.pending is not None:
            if self.answer:self.transcript.append(("AI (cancelled)",self.answer))
            self.pending=None;self.answer="";self.reason=""
            if notice:self.note("Generation cancelled.")
        if self.state=="GENERATING":self.state="PREVIEW" if self.preview else "READY"
    def stop(self):
        self.cancel(False)
        if self.engine is not None:
            self.message="Stopping "+self.name()+" safely...";self.render()
            if not self.engine.stop():
                self.state="STOPPING";self.note("Model did not exit gracefully. Switch/exit refused; retry /back or /mode.")
                return False
            self.engine=None
        self.actual_context=None
        self.state="PREVIEW" if self.preview else "OFFLINE"
        return True
    def set_context(self,n):
        old=self.context;self.popup=None
        if n==old and self.state in ("READY","PREVIEW","GENERATING","LOADING"):
            self.message="Already using context "+str(n);return
        if not self.stop():return
        self.context=n;self.last_budget=None;self.persist()
        if self.preview:
            self.note("PREVIEW CONTEXT: "+str(old)+" -> "+str(n)+" | Chat history retained.")
        else:
            self.note("Reloading context: "+str(old)+" -> "+str(n)+"; previous model stopped.")
            self.start(self.key,context_previous=old)
    def switch(self,key):
        old=self.key;self.popup=None
        if key==old and self.state in ("READY","PREVIEW","GENERATING","LOADING"):
            self.message="Already using "+self.name();return
        if not self.stop():return
        if self.preview:
            self.state="PREVIEW";self.key=key
            self.note("PREVIEW SWITCHED: "+self.name(old)+" -> "+self.name(key))
        else:
            self.note("Switching "+self.name(old)+" -> "+self.name(key)+"; previous model stopped.")
            self.start(key,old)
    def check_engine(self):
        if self.engine is None:return
        if self.engine.proc.poll() is not None and self.state not in ("LOADING","STOPPING"):
            self.cancel(False);self.engine.stop();self.engine=None;self.state="OFFLINE"
            self.note("Engine exited. See logs/chat-"+self.key+".log. Use /mode to restart.")
            return
        if self.state!="LOADING" or time.monotonic()-self.last_poll<1:return
        self.last_poll=time.monotonic()
        try:
            if self.engine.ready():
                self.state="READY";self.actual_context=self.engine.context
                if self.context_from is not None:
                    self.note("CONTEXT READY: "+str(self.context_from)+" -> "+str(self.actual_context)+" | Chat history retained.")
                elif self.switch_from is not None:
                    self.note("SWITCHED: "+self.name(self.switch_from)+" -> "+self.name())
                else:self.note("Model ready: "+self.name()+" | Context: "+str(self.actual_context))
                if self.actual_context!=self.context:
                    self.note("Engine reported "+str(self.actual_context)+" context tokens; requested "+str(self.context)+".")
                self.switch_from=None;self.context_from=None
            else:self.message="Loading / planning hardware... %ds"%int(time.monotonic()-self.engine.started)
        except Exception as exc:
            self.note("Model load failed: "+str(exc))
            if self.engine.stop():self.engine=None;self.state="OFFLINE"
            else:self.state="STOPPING"
    def persist(self):
        self.cfg.update(think=self.think,context=self.context)
        na.atomic(self.configfile,na.dumps(dict(self.cfg,ui=self.saved_ui) if os.getenv("NASAI_ENGLISH") else self.cfg).encode())
    def save(self):
        if not self.history:return
        self.saved=self.lib.save(self.session)
        if self.saved=="raw":self.note("Zstd unavailable. Saved uncompressed.")
    def options(self):
        lang={"zh":"简体中文","en":"English","auto":"跟随用户" if self.cfg["ui"]=="zh" else "Follow user"}
        labels=("界面语言","回答语言","摘要语言") if self.cfg["ui"]=="zh" else ("Interface","Reply language","Summary language")
        return [(label+"  "+lang[self.cfg[k]]+"  ↻","@"+k) for k,label in zip(ui.choices,labels)]+[("Model  "+self.name(),"/mode"),("Thinking  "+effort_label(self.think),"/think"),("Context  "+str(self.context),"/context"),("Preset  "+self.cfg["preset"]+"  default/precise/translation/creative","/settings preset "),("Strategy  "+self.cfg["strategy"]+"  auto/strict/sliding","/settings strategy "),("Recall  "+self.cfg["recall"]+"  on/off","/settings recall "),("Auto-resume  "+self.cfg["resume"]+"  on/off","/settings resume "),("System  "+self.session["system"],"/system ")]+[(k+"  "+str(self.cfg["params"].get(k,"default")),"/settings "+k+" ") for k in na.RANGES]+[("Performance toggle","/performance"),("Benchmark","/benchmark")]
    def dispatch(self,task,prompt="",after=""):
        if self.worker or self.state!="READY":raise ValueError("Requires idle live model. /cancel or /mode")
        extra=[]
        if task=="chat" and self.cfg["recall"]=="on":
            for word in na.re.findall(r"[\w]{3,}",prompt)[:4]:
                extra.extend(t for _,t in self.lib.search(word,self.session["id"],2))
        payload=dict(skill_system=getattr(self,"skill_system",""),reply=self.cfg["reply"],summary_lang=self.cfg["summary"],url=self.engine.url,model=self.engine.model,think=self.think,task=task,session=self.session,
                     prompt=prompt,params=self.cfg["params"],strategy=self.cfg["strategy"],extra="\n".join(dict.fromkeys(extra))[:1200])
        self.task=task;self.after=after;self.worker=Worker(payload);self.state="GENERATING"
        self.message=task+" running | /cancel to stop"
    def record(self,prompt,response):
        self.history.extend([dict(role="user",content=prompt),response])
        self.session["models"].append(self.key);self.session["final"]="";self.last_failed=""
        self.save()
    def begin(self,prompt):
        if self.worker and self.task=="check":self.cancel(False)
        if self.state not in ("READY","PREVIEW") or self.worker:
            self.message="Wait for model or /cancel first.";return
        self.last_budget=None;self.speed=None
        used=sum(file_input.estimate_tokens(m.get("content","")) for m in self.history)
        prompt,notes=file_input.expand_file_refs(prompt,self.context,used,lang=self.cfg["ui"])
        for n in notes:self.note(n)
        matched=(skillmod.resolve(prompt,self.explicit_skill)
                 if getattr(self,"explicit_skill",None) else [])  # only explicit skill rewrites
        self.explicit_skill=None
        self.skill_system=skillmod.compose_system(matched)
        if matched:self.note(("Skills: "+", ".join(x["name"] for x in matched)))
        if matched and compiler is not None and compiler_ux is not None and compiler.load_settings()["enabled"]:
            notice=compiler_ux.compiling_notice(matched[0]["name"],lang=self.cfg["ui"],available=compiler.model_available())
            self.note(notice);self.message=notice
            self.transcript.append(("YOU",prompt));self.scroll=0
            threading.Thread(target=self._compile_worker,args=(prompt,matched),daemon=True).start()
            return
        self._send(prompt)
    def _compile_worker(self,prompt,matched):
        try:
            compiled=compiler.compile_instruction("text",prompt,matched[0])
            text=compiled.get("instruction") or prompt
            # Chinese translation is preview-only; y sends English alone.
            translation=compiler.translate_preview(text) if text!=prompt else None
            self.compile_queue.put((prompt,text,compiler.describe(compiled,lang=self.cfg["ui"]),translation,False))
        except Exception as exc:
            self.compile_queue.put((prompt,prompt,"编译失败：%s。将用原文继续。"%exc,None,False))
    def _edited_preview_worker(self,pend,edited):
        translation=compiler.translate_preview(edited) if compiler is not None else None
        self.compile_queue.put((pend["original"],edited,"",translation,True))
    def check_compile(self):
        try:item=self.compile_queue.get_nowait()
        except queue.Empty:return
        original,compiled,note=item[:3]
        translation=item[3] if len(item)>3 else None
        edited=bool(item[4]) if len(item)>4 else False
        if note:self.note(note)
        if (compiler.load_settings()["preview"] or edited) and (compiled!=original or edited):
            self.pending_compiled={"original":original,"prompt":compiled,"translation":translation}
            self.note(compiler_ux.preview_notice(compiled,lang=self.cfg["ui"],translation=translation,edited=edited))
            self.message="重编预览：y 生成 | n 原指令 | c 修改" if self.cfg["ui"]=="zh" else "Rewrite preview: y send | n original | c edit"
            return
        self._send(compiled,already_shown=original)
    def compiled_choice(self,choice):
        pend=self.pending_compiled
        if not pend:return False
        action,prompt,_neg=compiler_ux.resolve(choice,pend["original"],pend["prompt"])
        if action=="invalid":
            self.message="重编预览：y 生成 | n 原指令 | c 修改";return True
        self.pending_compiled=None
        if action=="edit":
            self.editing_compiled=pend;self.buf=prompt;self.cursor=len(prompt)
            self.note(compiler_ux.edit_notice(lang=self.cfg["ui"]))
            self.message="修改后按 Enter 显示修改后预览（英文+中文翻译），再选 y/n/c" if self.cfg["ui"]=="zh" else "Edit, then Enter previews again (English + Chinese), then y/n/c"
            return True
        if choice=="n":self.note("不接受重编，使用原指令。" if self.cfg["ui"]=="zh" else "Rewrite rejected; original used.")
        self._send(prompt,already_shown=pend["original"]);return True
    def _send(self,prompt,already_shown=None):
        if not self.preview:self.dispatch("chat",prompt)
        if already_shown is None:self.transcript.append(("YOU",prompt))
        self.pending=prompt;self.answer="";self.reason="";self.scroll=0
        if self.preview:
            self.transcript.append(("AI [DEMO]",("已收到："+prompt+"\n模拟回答，未运行真实模型。" if self.cfg["ui"]=="zh" else "Message received: "+prompt+"\nSimulated reply; no model is running.")))
            self.pending=None;self.record(prompt,dict(role="assistant",content="[Demo reply]"))
            self.message="Preview reply saved | "+self.saved
    def finish(self,action):
        if self.worker:self.cancel(False)
        if self.history:
            self.save()
            if action in ("/clear","/new") and not self.session["final"] and self.state=="READY":
                self.dispatch("final",after=action);return
            if self.preview:
                self.session["final"]="[Demo summary] "+self.history[0]["content"][:80];self.save()
        self.perform(action)
    def perform(self,action):
        if action in ("/clear","/new"):
            self.session=na.fresh();self.history=self.session["messages"];self.transcript=[];self.used=None
            self.buf="";self.cursor=0;self.scroll=0;self.popup=None
            self.last_failed="";self.last_budget=None;self.note("已开始新对话：上下文已清空，历史记录保留（/history 查看）。" if action=="/new" else "New chat.");return
        if action.startswith("/load"):
            self.session=self.lib.load(action[5:].strip());self.history=self.session["messages"]
            self.transcript=[("YOU" if m["role"]=="user" else "AI",m["content"]) for m in self.history]
            self.last_failed="";self.used=None;self.last_budget=None
            self.note("Loaded "+self.session["id"]+" | "+self.session["final"]);return
        if self.stop():
            if action=="/stop":self.state="OFFLINE";self.note("Model stopped. /mode to load.");return
            self.exit_code={"/back":0,"/quit":10,"/eject":11}[action]
    def check_worker(self):
        if self.worker is None:return
        while True:
            try:event=self.worker.events.get_nowait()
            except queue.Empty:break
            kind=event.get("kind")
            if kind=="progress":self.message=event["message"]
            elif kind=="compact":
                self.session.update(cut=event["cut"],summary=event["summary"])
                self.save();self.used=event["total"]
                self.note("Summary saved | %d tokens, target %d | originals retained"%(self.used,event["target"]))
            elif kind in ("archive","bench"):
                self.worker.cancel();self.worker=None;self.state="READY"
                action=self.after;self.after=""
                if kind=="bench":
                    event.update(model=self.key,context=self.actual_context,time=time.time())
                    with self.profile.with_suffix(".jsonl").open("a") as f:f.write(na.dumps(event)+"\n")
                    self.note("Benchmark: %d tokens / %.2fs = %.2f tok/s incl. prompt"%(event["tokens"],event["seconds"],event["rate"]))
                elif "final" in event:
                    self.session["final"]=event["final"];self.save();self.perform(action)
                else:
                    self.used=event.get("total")
                    if self.task=="check":self.message="Ready | "+str(self.used)+" tokens | "+self.saved
                    if self.task=="compress":self.note("Context checked | "+str(self.used)+" tokens | "+self.saved)
                return
            elif kind=="budget":
                self.used=event["prompt"]
                self.last_budget=event
                label="unlimited" if event["budget"]<0 else str(event["budget"])
                self.message="Generating | think "+label+" tokens | remaining context "+str(event["output"])
                if event["budget"]>=0 and event["budget"]<EFFORTS[event["effort"]][1]:
                    self.note("Reasoning budget reduced to "+label+" tokens to fit the remaining context.")
            elif kind=="delta":
                if event.get("reset"):self.answer=event.get("content","");self.reason=event.get("reasoning","")
                else:self.answer+=event.get("content","");self.reason+=event.get("reasoning","")
            elif kind=="speed":self.speed=event.get("value")
            elif kind in ("done","error","closed"):
                if kind=="done" and self.pending is not None:
                    prompt=self.pending
                    response={"role":"assistant","content":self.answer}
                    if self.reason:response["reasoning_content"]=self.reason
                    try:self.record(prompt,response)
                    except Exception as exc:self.note("Autosave failed. Retry /save: "+str(exc))
                    if self.reason:self.transcript.append(("REASONING",self.reason))
                    self.transcript.append(("AI",self.answer or "[No text returned]"))
                    self.message=("Output limit reached" if event.get("finish_reason")=="length" else "Response complete")+(" | %.1f tok/s"%self.speed if isinstance(self.speed,(float,int)) else ".")
                else:
                    if self.answer:self.transcript.append(("AI (incomplete)",self.answer))
                    if self.pending:
                        self.last_failed=self.pending
                        if not self.buf:self.buf=self.pending;self.cursor=len(self.buf)
                    self.note(self.task+" failed: "+event.get("message","Stream disconnected"))
                self.worker.cancel();self.worker=None;self.pending=None;self.answer="";self.reason=""
                self.state="READY"
                action=self.after;self.after=""
                if action:
                    self.note("Final summary failed. Original saved. "+action+" proceeding.")
                    with (self.lib.path/"pending-summary.log").open("a") as f:f.write(self.session["id"]+"\n")
                    self.perform(action)
                elif kind=="done" and self.cfg["strategy"]=="auto":self.dispatch("check")
                break
    def set_effort(self,key):
        old=self.think;self.think=key;self.popup=None;self.persist()
        if key==old:
            self.message="Already using "+effort_label(key)
        else:
            self.note("THINKING: "+effort_label(old)+" -> "+effort_label(key)+
                      " | "+effort_budget_label(key)+" | Next message; no reload.")
        if self.pending is not None:
            self.message="Current generation unchanged. New effort applies to the next message."
    def cpu_status(self):
        from cpu_backend import runtime_status
        return runtime_status(engine=self.engine, english=self.cfg["ui"]=="en")+" | BigMoe --auto"
    def command(self,text):
        text=text.strip()
        op,_,arg=text.partition(" ");op=op.lower();arg=arg.strip()
        if self.worker and self.task=="check" and op in ("/clear","/new","/back","/quit","/stop","/eject","/load"):self.cancel(False)
        if op=="/settings":
            if not arg:self.popup="settings";self.sel=0;return
            key,_,val=arg.lower().partition(" ")
            if key in ui.choices:
                if val not in ui.choices[key]:raise ValueError(" / ".join(ui.choices[key]))
                self.cfg[key]=val;self.persist();self.note("Settings saved: "+arg);return
            na.setting(self.cfg,key,val.strip());self.persist();self.note("Settings saved: "+arg);return
        if op=="/performance":
            self.monitor=not self.monitor
            self.note("Monitor "+("ON" if self.monitor else "OFF")+" | "+self.cpu_status());return
        if op=="/help":
            self.note("/settings  /settings preset precise|translation|creative|default  /settings strategy auto|sliding|strict  /settings recall on|off (default off)\n/mode /think /context /status /performance /benchmark /system [text|-] /retry /continue /cancel\n/save /history [query] 历史列表（回车看详情 r 继续） /resume [query] 选择历史对话继续 /load [id] /memory [query] /compress /export md|txt|json|zst\n@文件路径 内联文件内容（可多文件/带引号） /skills 列表 /技能名 [消息] 调用 skill（未选不改写） /new 开始新对话（清空上下文，历史保留） /clear New chat | /stop Unload | /back Menu | /quit Exit | /eject Unmount AI | PgUp/PgDn scroll");return
        if op in ("/back","/quit","/stop","/clear","/new","/load","/eject"):
            if op=="/eject" and self.preview:self.note("Preview: eject disabled");return
            if op=="/load":arg=self.lib.load(arg)["id"]
            self.finish(op+(" "+arg if op=="/load" and arg else ""));return
        if op=="/system":
            if arg:self.session["system"]="" if arg=="-" else arg;self.save()
            self.note("System: "+(self.session["system"] or "(none)"));return
        if op=="/skills":
            allsk=skillmod.load_skills();dis=skillmod.load_disabled()
            if not allsk:self.note("没有 skills。" if self.cfg["ui"]=="zh" else "No skills.")
            else:self.note("\n".join(skillmod._label(allsk[n],dis,self.cfg["ui"]) for n in sorted(allsk))+
                ("\n用法：/技能名 [消息] 显式调用；未选 skill 不改写；菜单 K 管理启用/禁用。" if self.cfg["ui"]=="zh"
                 else "\nUse /<skill> [message] explicitly; no skill selected = no rewrite; menu K manages on/off."))
            return
        if op=="/save":self.save();self.note(self.session["id"]+" "+(self.saved if self.history else "empty"));return
        if op=="/history":
            self.open_history(arg);return
        if op=="/resume":
            self.open_history(arg,"resume");return
        if op=="/memory":
            if not arg:self.note(("FTS5" if self.lib.fts else "substring fallback")+" | "+self.session["summary"]+" "+self.session["final"])
            self.note("\n".join(i+" "+t for i,t in self.lib.search(arg)) or "No matches");return
        if op=="/export":self.note(str(self.lib.export(self.session,arg or "md")));return
        if op in ("/benchmark","/compress") and self.worker and self.task=="check":self.cancel(False)
        if op=="/benchmark":
            if self.preview:self.note("Benchmark requires a live model.")
            else:self.dispatch("bench")
            return
        if op=="/compress":
            if not self.history:self.note("Empty chat");return
            self.save()
            if self.preview:self.note("Demo: "+self.saved+" saved. Semantic summary requires live model.")
            else:self.dispatch("compress")
            return
        if op in ("/retry","/continue"):
            if self.worker and self.task=="check":self.cancel(False)
            if self.worker or self.state not in ("PREVIEW","READY"):raise ValueError("Wait or /cancel")
            if op=="/retry" and self.last_failed:self.begin(self.last_failed);return
            if not self.history:raise ValueError("No previous turn")
            if op=="/continue":self.begin("继续上一条回答，不重复已说过的内容。" if any("\u4e00"<=c<="\u9fff" for c in self.history[-2]["content"]) else "Continue the previous answer without repeating it.");return
            self.save();prompt=self.history[-2]["content"]
            self.history=self.history[:-2]
            self.session.update(id=na.fresh()["id"],messages=self.history,models=self.session["models"][:-1],summary="",cut=0,final="")
            self.transcript=[(m["role"],m["content"]) for m in self.history]
            self.note("Retry in new branch. Original retained.");self.begin(prompt);return
        text=text.lower()
        if text=="/mode":self.popup="mode";self.pick=KEYS.index(self.key)

        elif text=="/status":
            self.note(self.cpu_status())
            api=self.engine.url if self.engine and self.engine.url else "not connected"
            self.note("Model: "+self.name()+" | "+self.state+" | Context: "+
                      str(self.actual_context or self.context)+
                      " | API: "+api+" | Think: "+effort_label(self.think)+" | "+effort_budget_label(self.think)+" | Turns: "+str(len(self.history)//2))
            if self.last_budget:
                b=self.last_budget
                self.note("Last request: "+effort_label(b["effort"])+" | Prompt "+str(b["prompt"])+
                          " | Reasoning "+("unlimited" if b["budget"]<0 else str(b["budget"]))+" | Remaining context "+str(b["output"]))
        elif text=="/context":
            self.popup="context";self.context_pick=CONTEXT_CHOICES.index(self.context)
        elif text.startswith("/context "):
            arg=text.split(None,1)[1].strip().replace(",","")
            try:
                n=int(arg[:-1])*1024 if arg.endswith("k") else int(arg)
            except ValueError:n=0
            if n in CONTEXT_CHOICES:self.set_context(n)
            else:self.message="Use /context to choose 4K, 8K, 16K, 32K or 64K."
        elif text=="/think":
            self.popup="think";self.effort_pick=EFFORT_KEYS.index(self.think)
        elif text.startswith("/think "):
            arg=" ".join(text.split()[1:]).replace("-"," ").replace("_"," ")
            arg={"off":"instant","on":"medium","extra":"extra high"}.get(arg,arg)
            if arg in EFFORTS:self.set_effort(arg)
            else:self.message="Use /think to select Instant, Low, Medium, High, Extra High or Unlimited."
        elif text=="/cancel":self.cancel()
        elif op[1:] in skillmod.enabled_skills():
            self.explicit_skill=op[1:]
            if arg:self.begin(arg)
            else:self.message=(compiler_ux.skill_selected_notice(op[1:],lang=self.cfg["ui"],available=compiler.model_available()) if compiler is not None and compiler_ux is not None else "Skill armed: %s"%op[1:])
        else:self.message="Unknown command. Type /help."
    def keypress(self,k):
        if isinstance(k,tuple) and k and k[0]=="paste":
            if not self.popup:  # one instruction, blank lines included
                text=k[1][:max(0,16000-len(self.buf))]
                self.buf=self.buf[:self.cursor]+text+self.buf[self.cursor:];self.cursor+=len(text)
            return
        if self.history_keypress(k):return
        if self.popup=="settings":
            rows=self.options()
            if k==curses.KEY_UP:self.sel=(self.sel-1)%len(rows)
            elif k==curses.KEY_DOWN:self.sel=(self.sel+1)%len(rows)
            elif k=="\x1b":self.popup=None
            elif k in ("\n","\r",curses.KEY_ENTER):
                cmd=rows[self.sel][1]
                if cmd.startswith("@"):
                    name=cmd[1:];vals=ui.choices[name]
                    self.cfg[name]=vals[(vals.index(self.cfg[name])+1)%len(vals)]
                    self.persist();return
                self.popup=None
                if cmd.endswith(" "):self.buf=cmd;self.cursor=len(cmd)
                else:self.command(cmd)
            return
        if self.popup=="context":
            if k==curses.KEY_UP:self.context_pick=(self.context_pick-1)%len(CONTEXT_CHOICES)
            elif k==curses.KEY_DOWN:self.context_pick=(self.context_pick+1)%len(CONTEXT_CHOICES)
            elif k in ("1","2","3","4","5"):self.set_context(CONTEXT_CHOICES[int(k)-1])
            elif k in ("\n","\r",curses.KEY_ENTER):self.set_context(CONTEXT_CHOICES[self.context_pick])
            elif k=="\x1b":self.popup=None;self.message="Context selection cancelled."
            return
        if self.popup=="think":
            if k==curses.KEY_UP:self.effort_pick=(self.effort_pick-1)%len(EFFORT_KEYS)
            elif k==curses.KEY_DOWN:self.effort_pick=(self.effort_pick+1)%len(EFFORT_KEYS)
            elif k in ("1","2","3","4","5","6"):self.set_effort(EFFORT_KEYS[int(k)-1])
            elif k in ("\n","\r",curses.KEY_ENTER):self.set_effort(EFFORT_KEYS[self.effort_pick])
            elif k=="\x1b":self.popup=None;self.message="Thinking selection cancelled."
            return
        if self.popup=="mode":
            if k==curses.KEY_UP:self.pick=(self.pick-1)%len(KEYS)
            elif k==curses.KEY_DOWN:self.pick=(self.pick+1)%len(KEYS)
            elif k in ("1","2","3"):self.switch(KEYS[int(k)-1])
            elif k in ("\n","\r",curses.KEY_ENTER):self.switch(KEYS[self.pick])
            elif k=="\x1b":self.popup=None;self.message="Switch cancelled."
            return
        if self.pending_compiled and not self.buf and isinstance(k,str) and k.lower() in ("y","n","c"):
            self.compiled_choice(k.lower());return
        if k in ("\n","\r",curses.KEY_ENTER):
            text=self.buf.strip();self.buf="";self.cursor=0
            if self.editing_compiled is not None:
                pend,self.editing_compiled=self.editing_compiled,None
                if text:
                    # Edited text previews again (English + Chinese) with
                    # y/n/c; nothing is sent until y.
                    self.message="正在翻译修改后预览…" if self.cfg["ui"]=="zh" else "Translating edited preview…"
                    threading.Thread(target=self._edited_preview_worker,args=(pend,text),daemon=True).start()
                else:self.message="修改内容为空，已取消。"
            elif self.pending_compiled and compiler_ux is not None and compiler_ux.parse_choice(text):
                self.compiled_choice(compiler_ux.parse_choice(text))
            elif text.startswith(("/","／")):self.command("/"+text[1:])
            elif text:self.begin(text)
        elif k in (curses.KEY_BACKSPACE,"\x7f","\b"):
            if self.cursor:self.buf=self.buf[:self.cursor-1]+self.buf[self.cursor:];self.cursor-=1
        elif k==curses.KEY_DC:self.buf=self.buf[:self.cursor]+self.buf[self.cursor+1:]
        elif k==curses.KEY_LEFT:self.cursor=max(0,self.cursor-1)
        elif k==curses.KEY_RIGHT:self.cursor=min(len(self.buf),self.cursor+1)
        elif k in (curses.KEY_HOME,"\x01"):self.cursor=0
        elif k in (curses.KEY_END,"\x05"):self.cursor=len(self.buf)
        elif k==curses.KEY_PPAGE:self.scroll+=max(1,self.s.getmaxyx()[0]-8)
        elif k==curses.KEY_NPAGE:self.scroll=max(0,self.scroll-max(1,self.s.getmaxyx()[0]-8))
        elif k=="\x04":
            self.finish("/back")
        elif isinstance(k,str) and k.isprintable() and len(self.buf)<16000:
            self.buf=self.buf[:self.cursor]+k+self.buf[self.cursor:];self.cursor+=len(k)
    def read_key(self):
        k=self.s.get_wch()
        if k!="\x1b":return k
        seq=""
        self.s.timeout(60)
        try:
            for _ in range(2):
                v=self.s.get_wch()
                if not isinstance(v,str):return v
                seq+=v
            if seq=="[2":  # possible bracketed-paste start ESC[200~
                for _ in range(3):
                    v=self.s.get_wch()
                    if not isinstance(v,str):break
                    seq+=v
                if seq=="[200~":return ("paste",self._read_paste())
                seq=seq[:2]
        except curses.error:pass
        finally:self.s.timeout(100)
        return {"[A":curses.KEY_UP,"OA":curses.KEY_UP,"[B":curses.KEY_DOWN,"OB":curses.KEY_DOWN}.get(seq,"\x1b")
    def _read_paste(self):
        # Collect until ESC[201~; blank lines stay inside the one instruction.
        buf=[];self.s.timeout(1000)
        try:
            while len(buf)<16000:
                v=self.s.get_wch()
                if v=="\x1b":
                    tail=""
                    for _ in range(5):
                        c=self.s.get_wch()
                        if not isinstance(c,str):break
                        tail+=c
                    if tail=="[201~":break
                    buf.append("\x1b"+tail)
                elif isinstance(v,str):buf.append(v)
        except curses.error:pass
        finally:self.s.timeout(100)
        return "".join(buf).replace("\r\n","\n").replace("\r","\n")
    def run(self):
        try:
            while self.exit_code is None:
                try:
                    self.check_engine();self.check_worker();self.check_compile()
                    if self.exit_code is not None:break
                    self.render();self.keypress(self.read_key())
                except curses.error:pass
                except Exception as exc:
                    self.note("Error: "+str(exc))
                except KeyboardInterrupt:
                    if self.popup:self.popup=None
                    elif self.worker is not None:self.cancel()
                    elif self.state=="LOADING":self.stop()
                    else:self.buf="";self.cursor=0;self.message="Input cleared. /back returns to menu."
            return self.exit_code
        finally:
            if self.engine or self.worker:
                if not self.stop():raise RuntimeError("Engine still running; close it safely before removing SSD.")

def main():
    os.environ["VAGABRAIN_UI"]="1"
    if sys.argv[1:]==["--api-worker"]:api_worker();return 0
    if sys.argv[1:]==["--render-preview"]:
        with storage.preview_home(): return port.render_preview(lambda s:App(s,"fast",True))
    if sys.argv[1:] and sys.argv[1]=="--dry-run":
        key=sys.argv[2] if len(sys.argv)>2 else "fast"
        print(subprocess.list2cmdline(port.text_command(key,dry_run=True)))
        return 0
    if len(sys.argv) not in (2,3) or sys.argv[1] not in MODELS or (len(sys.argv)==3 and sys.argv[2]!="--preview"):
        raise SystemExit("Usage: chat.py fast|balanced|max [--preview]")
    preview=len(sys.argv)==3
    if not preview:
        if sys.platform not in ("linux","win32","darwin"):raise SystemExit("Unsupported platform")
        report=ROOT/"REPORT.md"
        if sys.platform=="linux" and (not report.is_file() or "DEPLOYMENT_VERIFIED" not in report.read_text().splitlines()):
            raise SystemExit("Deployment not verified; model launch locked.")
    if preview:
        with storage.preview_home(): return curses.wrapper(lambda s:App(s,sys.argv[1],preview).run())
    return curses.wrapper(lambda s:App(s,sys.argv[1],preview).run())
if __name__=="__main__":sys.exit(main())
