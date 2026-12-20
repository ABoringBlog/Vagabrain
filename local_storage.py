"""Host-local user storage for all three AI launchers.

The SSD contains code, models and runtimes.  This module deliberately does not
create anything on the SSD, including during previews and read-only checks.
"""
import argparse
from contextlib import contextmanager
import datetime as dt
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tempfile
import uuid
import zipfile

DIRS = ("memory", "images", "logs", "config")
MANIFEST = "localai-manifest.json"


def platform_name(name=None):
    return name or ("windows" if sys.platform == "win32" else "mac" if sys.platform == "darwin" else "linux")


def expand(value):
    return Path(os.path.expandvars(os.path.expanduser(str(value)))).resolve()


def default_parent(name=None, home=None):
    name = platform_name(name)
    return expand(home or (os.environ.get("USERPROFILE") if name == "windows" else None) or Path.home())


def resolve_storage(parent=None, storage_dir=None, name=None, home=None):
    if storage_dir:
        p = expand(storage_dir)
    else:
        p = expand(parent) if parent else default_parent(name, home)
        if p.name.lower() != "localai":
            p /= "localai"
    return p


def pointer_dir(name=None, home=None):
    name = platform_name(name)
    h = default_parent(name, home)
    if name == "windows":
        return expand(os.environ.get("LOCALAPPDATA") or h / "AppData/Local") / "ai-win-runtime"
    if name == "mac":
        return h / "Library/Application Support/localai"
    return h / ".config/localai"


def pointer_file(name=None, home=None):
    return pointer_dir(name, home) / "storage.json"


def storage_dir(name=None, home=None):
    override = os.environ.get("LOCALAI_HOME")
    if override:
        return resolve_storage(storage_dir=override)
    pointer = pointer_file(name, home)
    try:
        value = json.loads(pointer.read_text(encoding="utf-8"))["storage_dir"]
        return resolve_storage(storage_dir=value)
    except (OSError, ValueError, KeyError, TypeError):
        return resolve_storage(name=name, home=home)


def path(*parts):
    return storage_dir().joinpath(*parts)


def host_output(value, ssd_root):
    """Redirect an explicit output aimed at the SSD into host images."""
    target = expand(value)
    ssd = Path(ssd_root).resolve()
    return path("images", target.name) if target == ssd or ssd in target.parents else target


def ensure(storage=None):
    target = Path(storage) if storage else storage_dir()
    target.mkdir(parents=True, exist_ok=True)
    for name in DIRS:
        (target / name).mkdir(exist_ok=True)
    probe = target / (".write-test-" + uuid.uuid4().hex)
    try:
        probe.write_bytes(b"ok")
    finally:
        probe.unlink(missing_ok=True)
    return target


@contextmanager
def preview_home():
    """Isolate previews from both real host storage and the SSD."""
    previous = os.environ.get("LOCALAI_HOME")
    with tempfile.TemporaryDirectory(prefix="localai-preview-") as temp:
        os.environ["LOCALAI_HOME"] = str(Path(temp) / "localai")
        try:
            yield Path(os.environ["LOCALAI_HOME"])
        finally:
            if previous is None: os.environ.pop("LOCALAI_HOME", None)
            else: os.environ["LOCALAI_HOME"] = previous


def writable(storage=None, create=False):
    target = Path(storage) if storage else storage_dir()
    if create:
        try:
            ensure(target)
            return True
        except OSError:
            return False
    ancestor = target
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    return ancestor.is_dir() and os.access(ancestor, os.W_OK)


def atomic_text(target, value):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp-" + uuid.uuid4().hex)
    try:
        with tmp.open("xb") as stream:
            stream.write(value.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _check_outside_program(dest):
    program = Path(__file__).resolve().parent
    if dest == program or program in dest.parents:
        raise ValueError("Host storage must be outside the AI program folder: " + str(dest))
    if dest == dest.parent:
        raise ValueError("Host storage must not be a filesystem root: " + str(dest))


def _write_pointer(dest, name=None, home=None):
    ensure(dest)
    atomic_text(pointer_file(name, home), json.dumps({"version": 1, "storage_dir": str(dest)}, indent=2) + "\n")
    return dest


def adopt_existing(storage_dir_arg=None, name=None, home=None):
    """Use an existing localai folder in place: no copy, no overwrite."""
    dest = resolve_storage(storage_dir=storage_dir_arg) if storage_dir_arg else resolve_storage(name=name, home=home)
    _check_outside_program(dest)
    if not dest.is_dir():
        raise FileNotFoundError(dest)
    return _write_pointer(dest, name, home)


def configure_new(parent=None, storage_dir_arg=None, name=None, home=None):
    """Create a fresh empty localai at a chosen location (no copied data).

    Refuses a destination that already holds files, so declining the
    default folder can never silently reuse its contents.
    """
    dest = resolve_storage(parent, storage_dir_arg, name, home)
    _check_outside_program(dest)
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError("Destination already has files; choose an empty/new parent folder: " + str(dest))
    return _write_pointer(dest, name, home)


def default_storage(name=None, home=None):
    return resolve_storage(name=name, home=home)


def existing_default(name=None, home=None):
    """(path, file_count, bytes) if the default localai holds files, else None."""
    dest = default_storage(name, home)
    if not dest.is_dir():
        return None
    count, size = summary(dest)
    return (dest, count, size) if count else None


def prompt_existing_default(input_fn=input, print_fn=print, name=None, home=None):
    """Ask about an existing default localai BEFORE any install UI.

    Returns "use" (adopted in place), "new" (caller must run the
    create-new / choose-location flow and must not reuse the default
    files), or None (no default folder with files: enter normally).
    Waits for an explicit y/n answer; invalid answers are re-asked.
    """
    if os.environ.get("LOCALAI_HOME"):
        return None  # explicit override: already chosen, do not ask
    if os.environ.get("LOCALAI_FIRSTRUN_STORAGE_ANSWERED"):
        return os.environ["LOCALAI_FIRSTRUN_STORAGE_ANSWERED"] or None
    found = existing_default(name, home)
    if not found:
        return None
    dest, count, size = found
    print_fn("Found existing default localai folder: %s (%d files, %d bytes)" % (dest, count, size))
    print_fn("发现默认 localai 文件夹：%s（%d 个文件，%d 字节）" % (dest, count, size))
    while True:
        answer = input_fn("Use the files in this folder? 使用其中文件？[y/n] ").strip().lower()
        if answer in ("y", "yes"):
            adopt_existing(str(dest), name, home)
            os.environ["LOCALAI_FIRSTRUN_STORAGE_ANSWERED"] = "use"
            print_fn("Using existing localai: %s" % dest)
            return "use"
        if answer in ("n", "no"):
            os.environ["LOCALAI_FIRSTRUN_STORAGE_ANSWERED"] = "new"
            print_fn("Not using it; a new localai location will be created/chosen.")
            return "new"
        print_fn("Please answer y or n. 请输入 y 或 n。")


def choose_new_storage(input_fn=input, print_fn=print, name=None, home=None):
    """Choose-location flow after answering n: fresh folder, never the default files."""
    default = default_storage(name, home)
    while True:
        entered = input_fn("Parent folder for the NEW localai (localai will be created inside): ").strip()
        if not entered:
            print_fn("A parent folder is required so the existing default files are not reused.")
            continue
        dest = resolve_storage(parent=entered)
        if dest == default:
            print_fn("That is the existing default folder you declined; choose another parent folder.")
            continue
        try:
            result = configure_new(parent=entered, name=name, home=home)
        except (OSError, ValueError) as exc:
            print_fn("Cannot use that location: %s" % exc)
            continue
        print_fn("Resolved storage: %s" % result)
        return result


def configure(parent=None, storage_dir_arg=None, name=None, home=None):
    """Safely copy prior host contents before switching the host pointer."""
    dest = resolve_storage(parent, storage_dir_arg, name, home)
    _check_outside_program(dest)
    old = storage_dir(name, home)
    if dest != old and old.exists():
        if old in dest.parents:
            raise ValueError("New storage cannot be inside existing storage")
        if dest.exists() and any(dest.iterdir()):
            raise FileExistsError("Destination has data; choose an empty folder or import a ZIP: " + str(dest))
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copytree(old, dest, dirs_exist_ok=True, symlinks=False)
    return _write_pointer(dest, name, home)


def files(storage=None, exclude=None):
    base = Path(storage) if storage else storage_dir()
    if not base.exists():
        return []
    exclude = Path(exclude).resolve() if exclude else None
    result = []
    for p in base.rglob("*"):
        if p.is_symlink() or not p.is_file() or (exclude and p.resolve() == exclude):
            continue
        if p.name in ("swapfile", "swapfile.tmp") or p.name.endswith(".lock") or p.name.startswith((".tmp-", ".write-test-")) or ".tmp-" in p.name:
            continue
        result.append(p)
    return sorted(result)


def summary(storage=None, exclude=None):
    found = files(storage, exclude)
    return len(found), sum(p.stat().st_size for p in found)


def export_zip(destination, confirm=False, storage=None):
    if not confirm:
        return None
    base = Path(storage) if storage else storage_dir()
    dest = expand(destination)
    if dest.suffix.lower() != ".zip":
        dest = dest / ("localai-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".zip")
    dest.parent.mkdir(parents=True, exist_ok=True)
    selected = files(base, dest)
    manifest = {"format": "localai-host-storage", "version": 1,
                "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "source": str(base),
                "files": [{"path": p.relative_to(base).as_posix(), "size": p.stat().st_size} for p in selected]}
    tmp = dest.with_name(dest.name + ".tmp-" + uuid.uuid4().hex)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            for p in selected:
                z.write(p, "localai/" + p.relative_to(base).as_posix())
            z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2))
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() is not None:
                raise ValueError("ZIP integrity check failed")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest, len(selected), dest.stat().st_size


def inspect_zip(source):
    source = expand(source)
    if not source.is_file():
        raise FileNotFoundError(source)
    with zipfile.ZipFile(source) as z:
        if z.testzip() is not None:
            raise ValueError("ZIP integrity check failed")
        entries = []
        seen = set()
        for info in z.infolist():
            name = info.filename
            clean = name.replace("\\", "/")
            parts = PurePosixPath(clean).parts
            if (not parts or clean.startswith(("/", "\\")) or
                any(x in ("..", "") for x in parts) or any(":" in x for x in parts) or
                parts[0] not in ("localai", MANIFEST) or
                (parts[0] == MANIFEST and len(parts) != 1)):
                raise ValueError("Unsafe ZIP path: " + name)
            mode = info.external_attr >> 16
            kind = stat.S_IFMT(mode)
            if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("ZIP contains a symlink or special file: " + name)
            if not info.is_dir() and parts[0] == "localai":
                if len(parts) < 2 or clean in seen:
                    raise ValueError("Invalid or duplicate ZIP entry: " + name)
                seen.add(clean)
                entries.append(info)
        if not entries and not any(i.filename.startswith("localai/") for i in z.infolist()):
            raise ValueError("ZIP has no localai/ folder")
        manifest = None
        if MANIFEST in z.namelist():
            manifest = json.loads(z.read(MANIFEST))
            if manifest.get("format") != "localai-host-storage" or manifest.get("version") != 1:
                raise ValueError("Unsupported manifest")
            expected = {"localai/" + row["path"] for row in manifest["files"]}
            if expected != seen:
                raise ValueError("ZIP manifest file list differs from archive")
        return entries, manifest


def import_zip(source, confirm=False, storage=None):
    entries, manifest = inspect_zip(source)
    if not confirm:
        return None
    dest = Path(storage) if storage else storage_dir()
    _check_outside_program(dest.resolve())
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".localai-import-", dir=dest.parent))
    backup = dest.parent / ("localai-rollback-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6])
    try:
        with zipfile.ZipFile(expand(source)) as z:
            for info in entries:
                rel = PurePosixPath(info.filename.replace("\\", "/")).relative_to("localai")
                target = stage.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
        ensure(stage)
        # History may contain absolute output paths from the exporting host.
        old = manifest.get("source") if manifest else None
        if old and old != str(dest):
            hist = stage / "images/history.jsonl"
            if hist.is_file():
                text = hist.read_text(encoding="utf-8")
                text = text.replace(old.replace("\\", "\\\\"), str(dest).replace("\\", "\\\\"))
                text = text.replace(old, str(dest))
                atomic_text(hist, text)
        # Imported host identity and setup status must be checked on this host.
        for name in ("host-profile.json", "host-profile-win.json", "firstrun-state.json",
                     "firstrun-win-state.json", "firstrun-identity.json", "mac-setup.json"):
            (stage / "config" / name).unlink(missing_ok=True)
        had_old = dest.exists()
        if had_old:
            dest.rename(backup)
        try:
            stage.rename(dest)
        except Exception:
            if had_old:
                backup.rename(dest)
            raise
        return dest, len(entries), sum(i.file_size for i in entries), backup if had_old else None
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def interactive(action, language="zh"):
    zh = language != "en"
    base = storage_dir()
    if action == "export":
        count, size = summary(base)
        print((f"导出来源：{base} | {count} 个文件 | {size} 字节" if zh else
               f"Export source: {base} | {count} files | {size} bytes"))
        if input("确认导出？[y/N] " if zh else "Export? [y/N] ").strip().lower() not in ("y", "yes"):
            return 0
        raw = input("ZIP 文件或目录：" if zh else "ZIP file or directory: ").strip()
        if not raw:
            return 0
        dest = expand(raw)
        if dest.suffix.lower() != ".zip":
            dest = dest / ("localai-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".zip")
        if dest.exists() and input("文件已存在，覆盖？[y/N] " if zh else "File exists. Overwrite? [y/N] ").strip().lower() not in ("y", "yes"):
            return 0
        result = export_zip(dest, True, base)
        print((f"已导出：{result[0]} | {result[1]} 个文件 | {result[2]} 字节" if zh else
               f"Exported: {result[0]} | {result[1]} files | {result[2]} bytes"))
        return 0
    raw = input("导入 ZIP 路径：" if zh else "Import ZIP path: ").strip()
    if not raw:
        return 0
    entries, _ = inspect_zip(raw)
    print((f"ZIP 内容：{len(entries)} 个文件 | {sum(i.file_size for i in entries)} 字节" if zh else
           f"ZIP contents: {len(entries)} files | {sum(i.file_size for i in entries)} bytes"))
    print(("目标：" if zh else "Destination: ") + str(base))
    print("导入将替换当前 localai；原数据保存在同级 localai-rollback-* 文件夹。" if zh else
          "Import replaces current localai; previous data remains in sibling localai-rollback-* folder.")
    if input("确认导入？[y/N] " if zh else "Import? [y/N] ").strip().lower() not in ("y", "yes"):
        return 0
    result = import_zip(raw, True, base)
    print((f"已导入：{result[0]} | {result[1]} 个文件 | {result[2]} 字节" if zh else
           f"Imported: {result[0]} | {result[1]} files | {result[2]} bytes"))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=("show", "configure", "ensure", "export", "import",
                                        "default-info", "adopt-default", "configure-new"))
    ap.add_argument("value", nargs="?")
    ap.add_argument("--storage-parent")
    ap.add_argument("--storage-dir")
    ap.add_argument("--platform", choices=("windows", "mac", "linux"))
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--lang", choices=("zh", "en"), default="zh")
    a = ap.parse_args()
    if a.command == "show": print(storage_dir(a.platform)); return 0
    if a.command == "default-info":
        found = existing_default(a.platform)
        print("%s\t%d\t%d" % found if found else "")
        return 0 if found else 3
    if a.command == "adopt-default": print(adopt_existing(name=a.platform)); return 0
    if a.command == "configure-new":
        print(configure_new(a.storage_parent or a.value, a.storage_dir, a.platform)); return 0
    if a.command == "configure": print(configure(a.storage_parent or a.value, a.storage_dir, a.platform)); return 0
    if a.command == "ensure": print(ensure()); return 0
    if a.command in ("export", "import") and not a.value:
        return interactive(a.command, a.lang)
    if a.command == "export": print(export_zip(a.value, a.yes)); return 0
    if a.command == "import": print(import_zip(a.value, a.yes)); return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt):
        print("Cancelled. 已取消。")
        sys.exit(130)
    except (OSError, ValueError) as exc:
        print("FAILED: " + str(exc), file=sys.stderr)
        sys.exit(1)
