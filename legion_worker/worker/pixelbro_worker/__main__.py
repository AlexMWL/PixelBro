"""Command line (run with the worker's own Python):

  python -m pixelbro_worker              keep the worker running (restarts it if it crashes; used at logon)
  python -m pixelbro_worker serve        run the HTTPS service in this process
  python -m pixelbro_worker init [--name N] [--port P] [--new-code]
                                         create/refresh config.json and the certificate; prints the pairing info
  python -m pixelbro_worker status       is it running, and what is it doing (JSON)
  python -m pixelbro_worker pause|resume stop / start taking jobs
  python -m pixelbro_worker selftest     check the GPU works with PyTorch (CUDA)
  python -m pixelbro_worker download-image <repo>   fetch an image model into the worker's model cache
  python -m pixelbro_worker join <join.json>        join the Pixel Network (the installer does this when PixelBro's
                                                    server made the installer: join.json holds a one-time token)
"""

import argparse
import json
import logging
import logging.handlers
import os
import ssl
import subprocess
import sys
import time
from typing import Any, Dict

from . import __version__, config


def _setup_logging(to_console: bool) -> None:
    config.ensure_dirs()
    handlers: list = [logging.handlers.RotatingFileHandler(config.LOG_DIR / "worker.log", maxBytes=2_000_000,
                                                           backupCount=3, encoding="utf-8")]
    if to_console and sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    for noisy in ("httpx", "httpcore", "uvicorn.access", "diffusers", "transformers"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _local_client() -> Any:
    """A client for this PC's own dashboard API (loopback only). The network port only accepts the paired Mac's
    certificate, so local commands use the dashboard instead."""
    import httpx

    port = int(config.load().get("ui_port") or 6970)
    return httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10.0,
                        headers={"Host": f"127.0.0.1:{port}", "X-PixelBro-UI": "1"})


def cmd_init(args: argparse.Namespace) -> int:
    from .security import ensure_certificate, fingerprint

    config.ensure_dirs()
    cfg = config.load()
    if args.name:
        cfg["name"] = args.name.strip()[:40] or cfg["name"]
    if args.port:
        cfg["port"] = int(args.port)
    if args.new_code or not cfg.get("token"):
        cfg["token"] = config.new_token()
        config.CLIENT_CERT_PATH.unlink(missing_ok=True)  # a new code means a new pairing: forget the old Mac
    config.save(cfg)
    der = ensure_certificate(cfg["name"], force=args.new_cert)
    print(json.dumps({"name": cfg["name"], "port": cfg["port"], "code": config.pretty_code(cfg["token"]),
                      "fingerprint": fingerprint(der), "home": str(config.HOME)}))
    return 0


def cmd_serve(_args: argparse.Namespace) -> int:
    import uvicorn

    from .security import ensure_certificate

    _setup_logging(to_console=True)
    _crash_traces()
    from . import update

    if update.finish_staged():
        return 0  # new packages are in and the new code is in place: the supervisor starts it in a moment
    cfg = config.load()
    if not cfg.get("token"):
        logging.error("No pairing code yet: run setup.ps1 first.")
        return 2
    ensure_certificate(cfg["name"])
    from .localui import ui_app
    from .server import app

    # Once a Mac is paired, TLS itself refuses every other device: it must present the Mac's own certificate before
    # a single HTTP byte is read (the pairing code is still checked on top). Until then only pairing is possible.
    locked = config.CLIENT_CERT_PATH.exists()
    uv_cfg = uvicorn.Config(
        app, host="0.0.0.0", port=int(cfg["port"]), ssl_certfile=str(config.CERT_PATH), ssl_keyfile=str(config.KEY_PATH),
        ssl_cert_reqs=ssl.CERT_REQUIRED if locked else ssl.CERT_NONE,
        ssl_ca_certs=str(config.CLIENT_CERT_PATH) if locked else None,
        log_config=None, log_level="warning", access_log=False, timeout_keep_alive=30)
    uv_cfg.load()
    uv_cfg.ssl.minimum_version = ssl.TLSVersion.TLSv1_2
    from . import server as server_mod

    server_mod.tls["ctx"] = uv_cfg.ssl  # registering the Mac's certificate locks the live listener at once
    logging.getLogger("pixelbro_worker").info("network port %s: %s", cfg["port"],
                                              "paired Mac's certificate required" if locked else "waiting for pairing")
    server = uvicorn.Server(uv_cfg)
    # The dashboard for the person at this PC: loopback only, never on the network
    dashboard = uvicorn.Server(uvicorn.Config(
        ui_app, host="127.0.0.1", port=int(cfg.get("ui_port") or 6970), log_config=None, log_level="warning",
        access_log=False, lifespan="off"))

    def watch_stop_flag() -> None:
        # A clean shutdown (the music engine is stopped too) when pixelbro-worker.ps1 or the dashboard asks for one:
        # Windows has no SIGTERM to send a windowless process
        from .update import RESTART_FLAG

        while not server.should_exit:
            if config.STOP_FLAG.exists() or RESTART_FLAG.exists():
                # restart.flag (after an update): this process ends cleanly and the supervisor starts the new code
                logging.getLogger("pixelbro_worker").info("restart requested" if RESTART_FLAG.exists() else "stop requested")
                RESTART_FLAG.unlink(missing_ok=True)
                server.should_exit = True
                dashboard.should_exit = True
                return
            time.sleep(1)

    import asyncio
    import threading

    async def run_both() -> None:
        async def keep_dashboard() -> None:
            try:
                await dashboard.serve()
            except (SystemExit, OSError) as exc:  # its port is taken: the worker itself carries on
                logging.getLogger("pixelbro_worker").warning("dashboard couldn't start: %s", exc)

        task = asyncio.create_task(keep_dashboard())
        await server.serve()
        dashboard.should_exit = True
        try:
            from .vision import vision_manager
            vision_manager.shutdown()
        except Exception:
            pass
        await task

    threading.Thread(target=watch_stop_flag, daemon=True).start()
    asyncio.run(run_both())
    return 0


def cmd_supervise(_args: argparse.Namespace) -> int:
    """Keeps `serve` running: restarts it 5 s after a crash, stops when stop.flag appears (see pixelbro-worker.ps1)."""
    _setup_logging(to_console=False)
    log = logging.getLogger("pixelbro_worker")
    config.STOP_FLAG.unlink(missing_ok=True)
    flags = subprocess.CREATE_NO_WINDOW if config.IS_WINDOWS else 0
    exe = sys.executable
    if config.IS_WINDOWS and exe.lower().endswith("pythonw.exe"):
        exe = exe[:-len("pythonw.exe")] + "python.exe"  # the child needs real stdio for its own logging
    (config.HOME / "supervisor.pid").write_text(str(os.getpid()))
    from . import update

    update.RESTART_FLAG.unlink(missing_ok=True)
    while not config.STOP_FLAG.exists():
        log.info("starting the worker service")
        started = time.time()
        child = subprocess.Popen([exe, "-m", "pixelbro_worker", "serve"], cwd=str(config.HOME / "app"),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        (config.HOME / "worker.pid").write_text(str(child.pid))
        while child.poll() is None:
            if time.time() - started > update.CONFIRM_AFTER_SEC:
                update.confirm(started)  # a fresh update that has stayed up a minute is good (no-op otherwise)
            if config.STOP_FLAG.exists():
                # The service sees the flag too and shuts down cleanly (stopping the music engine); only force it
                # if it hangs. (On Windows, terminate() is an instant kill with no cleanup.)
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    child.kill()
                break
            time.sleep(1)
        if config.STOP_FLAG.exists():
            break
        try:
            update.note_start_result(started)  # a fresh update that keeps dying is rolled back
        except Exception as exc:
            log.warning("update check after exit failed: %s", exc)
        log.warning("worker service exited (code %s); restarting in 5 s", child.returncode)
        time.sleep(5)
    config.STOP_FLAG.unlink(missing_ok=True)
    for f in ("worker.pid", "supervisor.pid"):
        (config.HOME / f).unlink(missing_ok=True)
    log.info("worker stopped")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    cfg = config.load()
    out: Dict[str, Any] = {"running": False, "name": cfg["name"], "port": cfg["port"], "paused": cfg.get("paused")}
    try:
        with _local_client() as c:
            r = c.get("/api/state")
        if r.status_code == 200:
            out.update(running=True, health=r.json().get("health"))
        else:
            out["error"] = f"HTTP {r.status_code}"
    except Exception as exc:
        out["error"] = str(exc)[:200]
    print(json.dumps(out, indent=2))
    return 0 if out["running"] else 1


def cmd_pause(args: argparse.Namespace) -> int:
    want = args.command == "pause"
    try:
        with _local_client() as c:
            r = c.post("/api/pause" if want else "/api/resume")
        ok = r.status_code == 200
    except Exception:
        config.update(paused=want)  # not running: it starts in this state
        ok = True
    print("Paused: the PC won't take jobs until you resume." if want else "Resumed: the PC is taking jobs again.")
    return 0 if ok else 1


def cmd_selftest(_args: argparse.Namespace) -> int:
    try:
        import torch
    except ImportError as exc:
        print(json.dumps({"ok": False, "error": f"PyTorch is missing: {exc}"}))
        return 1
    res: Dict[str, Any] = {"torch": torch.__version__, "cuda_build": torch.version.cuda, "cuda": torch.cuda.is_available()}
    if res["cuda"]:
        props = torch.cuda.get_device_properties(0)
        res.update(gpu=props.name, vram_gb=round(props.total_memory / 1024**3, 1), compute=f"{props.major}.{props.minor}")
        try:
            a = torch.randn(512, 512, device="cuda", dtype=torch.float16)
            res["matmul_ok"] = bool(torch.isfinite((a @ a).float().sum()).item())
        except Exception as exc:
            res["matmul_ok"] = False
            res["error"] = str(exc)[:300]
    res["ok"] = bool(res["cuda"] and res.get("matmul_ok"))
    print(json.dumps(res))
    return 0 if res["ok"] else 1


def cmd_download_image(args: argparse.Namespace) -> int:
    from .image import download_image_model

    config.ensure_dirs()
    # Only the half-precision weights plus configs and tokenizers (about 7 GB for an SDXL model instead of 20+)
    path = download_image_model(args.repo)
    print(json.dumps({"ok": True, "repo": args.repo, "path": path}))
    return 0


def cmd_download_controlnet(_args: argparse.Namespace) -> int:
    """The ControlNet that keeps picture edits on the original's lines (2.5 GB)."""
    from huggingface_hub import hf_hub_download

    from .image import CONTROLNET_FILES, CONTROLNET_REPO

    config.ensure_dirs()
    paths = [hf_hub_download(CONTROLNET_REPO, f) for f in CONTROLNET_FILES]
    print(json.dumps({"ok": True, "repo": CONTROLNET_REPO, "paths": paths}))
    return 0


def _no_crash_dialogs() -> None:
    """A native crash (a GPU driver or library bug) must end the process, not leave it frozen behind Windows'
    "Application Error" dialog holding the GPU until someone clicks OK. The setting is inherited by every process
    this one starts (the service, ACE-Step)."""
    if not config.IS_WINDOWS:
        return
    try:
        import ctypes

        SEM_FAILCRITICALERRORS, SEM_NOGPFAULTERRORBOX, SEM_NOOPENFILEERRORBOX = 0x0001, 0x0002, 0x8000
        ctypes.windll.kernel32.SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX)
    except Exception:
        pass


def _crash_traces() -> None:
    """On a native crash, write every thread's Python stack to logs/crash.log (what was running, and where)."""
    import faulthandler

    try:
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        f = open(config.LOG_DIR / "crash.log", "a", encoding="utf-8")
        f.write(f"\n=== worker started {time.strftime('%Y-%m-%d %H:%M:%S')} (pid {os.getpid()}) ===\n")
        f.flush()
        faulthandler.enable(file=f, all_threads=True)
        _crash_traces.file = f  # kept open for the life of the process
    except OSError:
        pass


def _tailnet_ip() -> str:
    """This PC's Tailscale IPv4 address, or ''."""
    import shutil

    for exe in (shutil.which("tailscale"), r"C:\Program Files\Tailscale\tailscale.exe", "/usr/bin/tailscale",
                "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if exe and os.path.exists(exe):
            try:
                out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=10).stdout.split()
                if out and out[0].startswith("100."):
                    return out[0]
            except (OSError, subprocess.SubprocessError):
                pass
    return ""


def cmd_join(args: argparse.Namespace) -> int:
    """Asks PixelBro's server to pair with this PC: sends the one-time join token from the installer, this PC's
    Tailscale address and its pairing code over the tailnet. The server then pairs exactly as when the code is typed
    in by hand (it pins this PC's certificate only after the PC proves it knows the code)."""
    import httpx

    try:
        data = json.loads(open(args.file, encoding="utf-8").read())
        brain, token = str(data["brain_url"]).rstrip("/"), str(data["token"])
    except (OSError, ValueError, KeyError):
        print(json.dumps({"ok": False, "error": "join.json is missing or damaged."}))
        return 2
    cfg = config.load()
    if not cfg.get("token"):
        print(json.dumps({"ok": False, "error": "No pairing code yet: run setup first."}))
        return 2
    last = ""
    for _ in range(18):  # Tailscale and the worker may still be coming up
        ip = _tailnet_ip()
        if not ip:
            last = "Tailscale isn't connected on this PC yet."
            time.sleep(10)
            continue
        body = {"token": token, "kind": "worker", "address": f"{ip}:{cfg.get('port') or config.DEFAULT_PORT}",
                "code": cfg["token"], "name": cfg.get("name") or ""}
        try:
            r = httpx.post(brain + "/api/v1/network/join", json=body, timeout=90)
        except httpx.HTTPError as exc:
            last = f"Couldn't reach PixelBro's server at {brain}: {exc}"
            time.sleep(10)
            continue
        try:
            detail = r.json()
        except ValueError:
            detail = {"detail": r.text[:300]}
        if r.status_code == 200:
            print(json.dumps({"ok": True, **detail}))
            return 0
        print(json.dumps({"ok": False, "error": detail.get("detail") or f"HTTP {r.status_code}"}))
        return 1
    print(json.dumps({"ok": False, "error": last}))
    return 1


def main() -> int:
    _no_crash_dialogs()
    parser = argparse.ArgumentParser(prog="pixelbro_worker", description=f"PixelBro Worker {__version__}")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve")
    sub.add_parser("supervise")
    p_init = sub.add_parser("init")
    p_init.add_argument("--name", default="")
    p_init.add_argument("--port", type=int, default=0)
    p_init.add_argument("--new-code", action="store_true")
    p_init.add_argument("--new-cert", action="store_true")
    sub.add_parser("status")
    sub.add_parser("pause")
    sub.add_parser("resume")
    sub.add_parser("selftest")
    p_dl = sub.add_parser("download-image")
    p_dl.add_argument("repo")
    sub.add_parser("download-controlnet")
    p_join = sub.add_parser("join")
    p_join.add_argument("file")
    args = parser.parse_args()
    handlers = {"serve": cmd_serve, "init": cmd_init, "status": cmd_status, "pause": cmd_pause, "resume": cmd_pause,
                "selftest": cmd_selftest, "download-image": cmd_download_image,
                "download-controlnet": cmd_download_controlnet, "supervise": cmd_supervise, None: cmd_supervise,
                "join": cmd_join}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
