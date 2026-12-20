# Sourced by the NAS AI launcher
state="$LOCALAI_DIR/config/nasai-setup"
font=NotoSansMonoCJKsc-Regular.otf
dest="$HOME/.local/share/fonts/nasai/$font"
bin=/usr/local/bin/ai
admin() {
 if (( EUID == 0 )); then "$@"; elif command -v sudo >/dev/null; then sudo "$@"; else echo "Administrator access unavailable."; return 1; fi
}
doctor() {
 local x
 for x in python3 findmnt flock fc-cache; do command -v "$x" || echo "Missing: $x"; done
 python3 -c 'import sys,sqlite3,curses,ctypes;print("Python",sys.version.split()[0],"encoding",sys.stdout.encoding);sqlite3.connect(":memory:").execute("create virtual table t using fts5(x)");print("SQLite FTS5 OK")' || echo "Python dependencies incomplete."
 [[ -f "$dest" ]] && echo "Offline font installed." || echo "Bundled font not installed here."
 [[ -x "$bin" ]] && echo "Shortcut present." || echo "Shortcut missing."
 echo "Launch password: $(python3 "$ROOT/firstrun.py" --password-status 2>/dev/null || echo unknown)"
 [[ -w "$ROOT" ]] || echo "AI volume not writable by this user."
 echo "SSH and VM terminals use the client font and input method."
}
save_language() {
 python3 - "$LOCALAI_DIR/memory/settings.json" "$1" <<'PYLANG'
import sys,json,os,tempfile,pathlib,stat
p=pathlib.Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True)
d=json.loads(p.read_text()) if p.is_file() else {}
d["ui"]=sys.argv[2]
fd,tmp=tempfile.mkstemp(prefix=".settings-",dir=p.parent)
try:
    if p.exists():os.fchmod(fd,stat.S_IMODE(p.stat().st_mode))
    with os.fdopen(fd,"w") as f:
        json.dump(d,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)
finally:
    if os.path.exists(tmp):os.unlink(tmp)
PYLANG
}
choose_new_storage() {
 # After answering n: fresh localai only; empty/default/nonempty refused.
 local parent
 while :; do
  read -r -p "Parent folder for the NEW localai (localai will be created inside): " parent || return 1
  if [[ -z "$parent" ]]; then echo "A parent folder is required so the existing default files are not reused."; continue; fi
  if LOCALAI_DIR="$(python3 -B "$ROOT/local_storage.py" configure-new --storage-parent "$parent")"; then
   echo "Resolved storage: $LOCALAI_DIR"; return 0
  fi
  echo "Cannot use that location; choose another parent folder."
 done
}
wizard() {
 local LC_ALL=C key seq index=0 i ans f failed=0 lang=zh storage_answer="" info dpath dcount dsize cols
 # Existing default localai first: wait for y/n before the install UI.
 if [[ -z "${LOCALAI_HOME:-}" && -z "${LOCALAI_FIRSTRUN_STORAGE_ANSWERED:-}" ]]; then
  if info="$(python3 -B "$ROOT/local_storage.py" default-info 2>/dev/null)"; then
   IFS=$'\t' read -r dpath dcount dsize <<< "$info"
   echo "Found existing default localai folder: $dpath ($dcount files, $dsize bytes)"
   echo "发现默认 localai 文件夹：$dpath（$dcount 个文件，$dsize 字节）"
   while :; do
    read -r -p "Use the files in this folder? 使用其中文件？[y/n] " ans || return 1
    case "${ans,,}" in
     y|yes) LOCALAI_DIR="$(python3 -B "$ROOT/local_storage.py" adopt-default)" || return 1
            storage_answer=use; export LOCALAI_FIRSTRUN_STORAGE_ANSWERED=use
            echo "Using existing localai: $LOCALAI_DIR"; break;;
     n|no) storage_answer=new; export LOCALAI_FIRSTRUN_STORAGE_ANSWERED=new
           echo "Not using it; a new localai location will be created/chosen."; break;;
     *) echo "Please answer y or n. 请输入 y 或 n。";;
    esac
   done
  fi
 fi
 state="$LOCALAI_DIR/config/nasai-setup"
 local labels=("Install ai shortcut (/usr/local/bin/ai, may require sudo)" "Enable UTF-8 for this app only" "Install offline Chinese monospace font for this user" "Install runtime packages (network and admin access)" "Record local hardware information" "Change storage location (default: $HOME/localai; current: $LOCALAI_DIR)")
 local checks=(1 1 1 0 1 0)
 [[ "$storage_answer" == new ]] && checks[5]=1
 if [[ -f "$LOCALAI_DIR/memory/settings.json" ]]; then
  lang=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("ui","zh"))' "$LOCALAI_DIR/memory/settings.json" 2>/dev/null) || lang=zh
 fi
 [[ "$lang" == en ]] || lang=zh
 while :; do
  printf '\033[2J\033[HFIRST-RUN SETUP\n\n'
  [[ $index == 0 ]] && printf '> ' || printf '  '
  if [[ $lang == zh ]]; then echo "Interface Language: Chinese (Default)"; else echo "Interface Language: English"; fi
  for i in 1 2 3 4 5 6; do
   [[ $i == "$index" ]] && printf '> ' || printf '  '
   [[ ${checks[i-1]} == 1 ]] && printf '[x] ' || printf '[ ] '
   cols=$(tput cols 2>/dev/null || echo 80); ((cols>12)) || cols=80
   printf '%s\n' "${labels[i-1]:0:$((cols-8))}"
  done
  printf '\nUp/Down: Move   Space: Toggle   Enter: Apply   S: Skip   Esc: Exit\n'
  echo "For SSH, choose a CJK font and input method on the client."
  echo "System packages are shared and will not be removed by uninstall."
  IFS= read -rsn1 key || return 1
  case "$key" in
   $'\e') seq=""; IFS= read -rsn2 -t 1 seq || true
    case "$seq" in '[A'|'OA') index=$(((index+6)%7));; '[B'|'OB') index=$(((index+1)%7));; '') return 1;; esac;;
   ' ') if ((index==0)); then if [[ $lang == zh ]]; then lang=en; else lang=zh; fi; else checks[index-1]=$((1-checks[index-1])); fi;;
   s|S) if [[ "$storage_answer" == new ]]; then choose_new_storage || return 1; state="$LOCALAI_DIR/config/nasai-setup";
        else python3 -B "$ROOT/local_storage.py" configure --storage-dir "$LOCALAI_DIR" >/dev/null || return 1; fi
        mkdir -p "$state" && touch "$state/done";return $?;;
   '') break;;
  esac
 done
 if [[ "$storage_answer" == new ]]; then
   choose_new_storage || return 1
  elif (( checks[5] )); then
   read -r -p "Parent folder (localai will be created): " parent
   if [[ -n "$parent" ]]; then LOCALAI_DIR="$(python3 -B "$ROOT/local_storage.py" configure --storage-parent "$parent")" || return 1
   else LOCALAI_DIR="$(python3 -B "$ROOT/local_storage.py" configure)" || return 1; fi
  else
   LOCALAI_DIR="$(python3 -B "$ROOT/local_storage.py" configure --storage-dir "$LOCALAI_DIR")" || return 1
  fi
  echo "Resolved host storage: $LOCALAI_DIR"
  state="$LOCALAI_DIR/config/nasai-setup"
  mkdir -p "$state" || return 1
 if (( checks[3] )); then
  if command -v apt-get >/dev/null; then admin apt-get install python3 libzstd1 util-linux fontconfig || failed=1
  elif command -v dnf >/dev/null; then admin dnf install python3 libzstd util-linux fontconfig || failed=1
  elif command -v apk >/dev/null; then admin apk add python3 zstd-libs util-linux fontconfig || failed=1
  else echo "Unsupported package manager. Install dependencies manually.";failed=1;fi
 fi
 if (( checks[0] )); then
  if [[ -f "$ROOT/config/portable.json" ]]; then
   # Portable USB copy: shortcut points at THIS folder (any drive/path).
   # If the USB path changes, re-run first-run from the folder to refresh it.
   local launcher; launcher="$(mktemp)"
   printf '#!/usr/bin/env bash\nexec bash %q "$@"\n' "$ROOT/ai" > "$launcher"
   if [[ -e "$bin" || -L "$bin" ]] && ! cmp -s "$launcher" "$bin"; then
    echo "Existing shortcut left unchanged (delete $bin and re-run setup to point it at this USB folder).";failed=1
   elif admin install -m755 "$launcher" "$bin"; then touch "$state/shortcut";echo "Shortcut installed: $bin -> $ROOT/ai";
   else failed=1;fi
   rm -f "$launcher"
  elif [[ -e "$bin" || -L "$bin" ]]; then
   cmp -s "$ROOT/ai-open" "$bin" && echo "Shortcut already present." || { echo "Existing shortcut left unchanged.";failed=1; }
  elif admin install -m755 "$ROOT/ai-open" "$bin"; then touch "$state/shortcut";else failed=1;fi
 fi
 if (( checks[1] ));then touch "$state/utf8"; fi
 if (( checks[2] ));then
  if [[ -e "$dest" || -L "$dest" ]];then
   cmp -s "$ROOT/$font" "$dest" || { echo "Existing font left unchanged.";failed=1; }
  elif mkdir -p "$(dirname "$dest")" && cp "$ROOT/$font" "$dest";then
   touch "$state/font"
   if command -v fc-cache >/dev/null;then fc-cache -f "$(dirname "$dest")" || true;fi
   echo "Select Noto Sans Mono CJK SC in your terminal. Restart it if needed."
  else failed=1;fi
 fi
 if (( checks[4] ));then (uname -m; grep -m1 'model name' /proc/cpuinfo; grep MemTotal /proc/meminfo) > "$state/hardware";fi
 if ! save_language "$lang"; then echo "Language could not be saved. Run setup again."; return 1; fi
 if [[ ! -f "$LOCALAI_DIR/config/password.json" && -t 0 ]]; then python3 "$ROOT/firstrun.py" --password-set --first || true; fi
 if ((failed));then echo "Some steps failed. Run setup again to retry.";else echo "Setup complete.";fi
 touch "$state/done" || return 1
 return 0
}
remove_setup() {
 local ans
 read -r -p "Remove ai shortcut, user font and setup flags created here? Type yes: " ans || return 1
 [[ "$ans" == yes ]] || return 0
 if [[ -f "$state/shortcut" ]] && cmp -s "$ROOT/ai-open" "$bin";then admin rm -- "$bin" || return 1;fi
 if [[ -f "$state/font" ]] && cmp -s "$ROOT/$font" "$dest";then rm -- "$dest" || return 1;fi
 rm -f "$state"/{done,font,shortcut,hardware,utf8}
 echo "Local setup removed. Models and host conversations retained; shared packages retained."
}
case "${1:-}" in
 setup) wizard || exit $?; shift;;
 doctor) doctor;exit $?;;
 uninstall) remove_setup;exit $?;;
 --english) export NASAI_ENGLISH=1;shift;;
esac
if [[ $# == 0 && -t 0 && -t 1 && ! -f "$state/done" ]];then wizard || exit 0;fi
if [[ -f "$state/utf8" ]];then export PYTHONUTF8=1 LC_ALL=C.UTF-8;fi
