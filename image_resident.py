"""Resident image generation service client.

Owns one sd-server subprocess per (tier, planner-args) so consecutive
generations reuse the resident weight cache instead of reloading the
model on every command. Residency follows the planner budget passed
at startup (--max-ram/--params-backend/...): weights cache inside the
budget, the remainder streams from storage exactly as one-shot sd-cli
does, so a 1GiB cap degrades to pure streaming while the process
stays resident. Quality parameters are never rewritten here.

Fallback contract: any failure before sampling raises ResidentError
and the caller falls back to the one-shot runner. IMAGE_RESIDENT=off
disables residency entirely.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

CTX_FLAGS_WITH_VALUE = {
    "--backend", "--params-backend", "--max-ram", "--max-vram",
    "--threads", "--segmented-compute", "--auto-fit", "--attn-type",
    "--batched-cfg",
}
CTX_FLAGS_BARE = {"--mmap", "--no-mmap", "--disable-prefetch"}
GEN_FLAGS_WITH_VALUE = {
    "--vae-scratch-dir", "--vae-workspace-mb", "--checkpoint-dir",
    "--resume-from",
}


class ResidentError(RuntimeError):
    pass


def split_planner_args(args):
    """Split planner sd-cli args into (server startup ctx args, gen dict).

    VAE segmented/scratch/workspace and checkpoint/resume are
    per-request JSON fields; placement/budget flags are context
    (startup) settings. Unknown flags raise so we never silently
    drop a planner decision -- caller falls back to one-shot.
    """
    ctx, gen = [], {}
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in CTX_FLAGS_WITH_VALUE:
            ctx += [tok, args[i + 1]]
            i += 2
        elif tok in CTX_FLAGS_BARE:
            # --disable-prefetch is a context (startup) setting in
            # sd.cpp (ContextConfig.disable_prefetch); the planner
            # emits it at tiny budgets (io buffer < 64MiB), exactly
            # the extreme-memory case residency must also serve.
            # Unmapped, split raised and every such run silently
            # fell back to one-shot.
            ctx.append(tok)
            i += 1
        elif tok == "--vae-segmented":
            gen.setdefault("vae_tiling_params", {})["segmented"] = True
            gen["vae_tiling_params"]["enabled"] = False
            i += 1
        elif tok == "--vae-scratch-dir":
            gen.setdefault("vae_tiling_params", {})["scratch_dir"] = args[i + 1]
            i += 2
        elif tok == "--vae-workspace-mb":
            gen.setdefault("vae_tiling_params", {})["workspace_bytes"] = \
                int(float(args[i + 1])) * 1024 * 1024
            i += 2
        elif tok == "--checkpoint-dir":
            gen["checkpoint_dir"] = args[i + 1]
            i += 2
        elif tok == "--resume-from":
            gen["resume_from"] = args[i + 1]
            i += 2
        else:
            raise ResidentError("unmapped planner flag: " + tok)
    # Last occurrence wins for value flags (planner + launcher may both
    # emit --threads) and for the mmap pair, so the server command
    # carries each startup setting exactly once.
    deduped, seen = [], set()
    i = len(ctx) - 1
    while i >= 0:
        tok = ctx[i]
        if tok in ("--mmap", "--no-mmap"):
            if "mmap" not in seen:
                deduped.append(tok); seen.add("mmap")
            i -= 1
        elif i > 0 and ctx[i - 1] in CTX_FLAGS_WITH_VALUE:
            if ctx[i - 1] not in seen:
                deduped += [tok, ctx[i - 1]]; seen.add(ctx[i - 1])
            i -= 2
        else:
            if tok not in seen:
                deduped.append(tok); seen.add(tok)
            i -= 1
    return list(reversed(deduped)), gen


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def state_path():
    """Attach state for the resident watchdog.

    Written on start, removed on clean stop: a crash leaves it behind
    and resident_watchdog revives the same command; a deliberate stop
    removes it and the watchdog stays out.
    """
    try:
        import local_storage
        base = local_storage.storage_dir()
    except Exception:
        base = Path(os.environ.get("LOCALAI_HOME")
                    or Path.home() / "localai")
    return Path(base) / "config" / "image-resident.json"


def _write_state(server):
    try:
        path = state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "pid": server.proc.pid, "port": server.port,
            "tier": server.tier, "cmd": server.cmd,
            "cwd": str(Path(server.binary).parent),
            "started": time.time()}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _clear_state(server):
    try:
        path = state_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        pid = getattr(server.proc, "pid", None)
        if pid is None or int(data.get("pid", -1)) == pid:
            path.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError, AttributeError):
        pass


class ResidentImageServer:
    def __init__(self, binary, tier, tier_args, planner_args_list,
                 root, env=None, popen_kwargs=None, log_path=None):
        self.binary = str(binary)
        self.tier = tier
        self.root = str(root)
        self.env = env
        self.popen_kwargs = popen_kwargs or {}
        self.log_path = log_path
        ctx_args, self.gen_defaults = split_planner_args(planner_args_list)
        # sd-server authorizes DGL writes only below --output-dir.
        # Keep per-request files together under a dedicated host dir.
        tiling = self.gen_defaults.get("vae_tiling_params", {})
        checkpoint = (self.gen_defaults.get("checkpoint_dir")
                      or self.gen_defaults.get("resume_from"))
        if checkpoint and Path(checkpoint).is_absolute():
            output = Path(checkpoint).parent
            if output == Path(output.anchor) or output == Path(root):
                raise ResidentError(
                    "checkpoint requires a dedicated output directory")
            ctx_args += ["--output-dir", str(output)]
            if tiling.get("scratch_dir") and not Path(
                    tiling["scratch_dir"]).is_relative_to(output):
                tiling["scratch_dir"] = str(output / "vae-scratch")
        elif tiling.get("scratch_dir"):
            ctx_args += ["--output-dir", tiling["scratch_dir"]]
        self.port = free_port()
        self.cmd = [self.binary,
                    "--listen-ip", "127.0.0.1",
                    "--listen-port", str(self.port),
                    "--weight-residency-ttl", "-1",
                    # Bounded plans stream explicitly: eager loading
                    # would blow the 1/2GiB cap before sampling.
                    *([] if "--disable-prefetch" in ctx_args
                      else ["--eager-load"]),
                    "--model-dir", str(Path(root) / "models")] \
            + list(tier_args) + ctx_args
        self.proc = None
        self.generations = 0

    @property
    def key(self):
        # Port is ephemeral; identity is tier + startup arguments.
        return (self.tier, tuple(
            tok for tok in self.cmd if tok != str(self.port)))

    def _url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def _request(self, method, path, payload=None, timeout=30):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            self._url(path), data=data, method=method,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def start(self, timeout=1800, attempts=4):
        if self.proc and self.proc.poll() is None:
            return
        if not Path(self.binary).is_file():
            raise ResidentError("sd-server missing: " + self.binary)
        # Spawn can die transiently during DLL init on Windows
        # (0xC0000142, observed 2026-12-28 twice: first spawn and a
        # budget-switch respawn, both dead within ~4s while the same
        # binary then ran for hours). Retry early exits with backoff;
        # a start timeout is not retried.
        last_rc = None
        for attempt in range(max(1, attempts)):
            if attempt:
                time.sleep(min(30, 5 * attempt))
            log = open(self.log_path, "ab") if self.log_path \
                else subprocess.DEVNULL
            self.proc = subprocess.Popen(
                self.cmd, stdout=log, stderr=subprocess.STDOUT,
                cwd=str(Path(self.binary).parent), env=self.env,
                **self.popen_kwargs)
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self.proc.poll() is not None:
                    last_rc = self.proc.returncode
                    break
                try:
                    self._request("GET", "/sdcpp/v1/models/status",
                                  timeout=5)
                    _write_state(self)
                    return
                except Exception:
                    time.sleep(0.5)
            else:
                raise ResidentError("sd-server start timeout")
        raise ResidentError(
            "sd-server exited rc=%s after %d attempts"
            % (last_rc, max(1, attempts)))

    def stop(self):
        _clear_state(self)  # clean stop: watchdog must not revive
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def generate(self, prompt, negative, width, height, steps, seed=-1,
                 init_img="", strength=0.75, output=None,
                 progress=None, poll_seconds=1.0, cfg=None):
        """One generation on the resident process. Returns output Path.

        cfg, when given, overrides the tier's fixed --cfg-scale startup
        value for this request only (sd-server JSON:
        sample_params.guidance.txt_cfg, parsed in examples/common).
        """
        self.start()
        payload = dict(self.gen_defaults)
        sample_params = {"sample_steps": int(steps)}
        if cfg is not None:
            sample_params["guidance"] = {"txt_cfg": float(cfg)}
        payload.update({
            "prompt": prompt,
            "negative_prompt": negative,
            "width": int(width), "height": int(height),
            "sample_params": sample_params,
        })
        if seed is not None and seed >= 0:
            payload["seed"] = int(seed)
        if init_img:
            data = Path(init_img).read_bytes()
            payload["init_image"] = base64.b64encode(data).decode()
            payload["strength"] = float(strength)
        try:
            resp = self._request("POST", "/sdcpp/v1/img_gen", payload,
                                 timeout=60)
        except urllib.error.HTTPError as exc:
            raise ResidentError("img_gen HTTP %s: %s" % (
                exc.code, exc.read().decode("utf-8", "replace")[:500]))
        images = _extract_images(resp)
        poll = resp.get("poll_url") or (
            "/sdcpp/v1/jobs/" + resp["id"] if resp.get("id") else None)
        while not images and poll:
            time.sleep(poll_seconds)
            job = self._request("GET", poll, timeout=30)
            status = str(job.get("status", "")).lower()
            if progress:
                progress(job)
            if status in ("failed", "error", "cancelled", "canceled"):
                raise ResidentError("job %s: %s" % (
                    status, job.get("error") or job))
            images = _extract_images(job)
            if status in ("completed", "done", "succeeded") and not images:
                raise ResidentError("job completed without image: %s" % job)
        if not images:
            raise ResidentError("no image in response: %s" % str(resp)[:500])
        raw = images[0]
        if "," in raw[:64]:
            raw = raw.split(",", 1)[1]
        blob = base64.b64decode(raw)
        out = Path(output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(blob)
        self.generations += 1
        return out


def _extract_images(obj):
    if not isinstance(obj, dict):
        return []
    for key in ("images", "result_images_b64", "result_images"):
        val = obj.get(key)
        if isinstance(val, list) and val:
            return [v if isinstance(v, str) else v.get("b64_json", "")
                    for v in val]
    result = obj.get("result")
    if isinstance(result, dict):
        return _extract_images(result)
    return []


class ResidentManager:
    """One resident server at a time; tier/budget change restarts it."""

    def __init__(self):
        self.server = None

    def get(self, binary, tier, tier_args, planner_args_list, root,
            env=None, popen_kwargs=None, log_path=None):
        candidate = ResidentImageServer(
            binary, tier, tier_args, planner_args_list, root,
            env=env, popen_kwargs=popen_kwargs, log_path=log_path)
        if self.server is not None and self.server.key == candidate.key \
                and self.server.proc and self.server.proc.poll() is None:
            # Startup ctx is identical, so the process is reused -- but
            # gen_defaults are per-request fields (checkpoint-dir is
            # fresh per run, vae workspace follows this run's size /
            # budget, resume-from is one-shot). Keeping the first
            # run's values would send generation 2 into generation
            # 1's checkpoint dir (sd.cpp refuses a dir already holding
            # a checkpoint), repeat a resume, or decode VAE with a
            # stale workspace bound. Refresh them on reuse.
            self.server.gen_defaults = candidate.gen_defaults
            if candidate.log_path:
                self.server.log_path = candidate.log_path
            return self.server
        self.shutdown()
        self.server = candidate
        return self.server

    def shutdown(self):
        if self.server is not None:
            self.server.stop()
            self.server = None


MANAGER = ResidentManager()


def resident_enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get("IMAGE_RESIDENT", "on")).lower() not in (
        "off", "0", "no", "false")
