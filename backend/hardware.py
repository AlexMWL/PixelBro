"""A detailed hardware snapshot of the Mac for the host (GET /api/v1/hardware): per-core CPU, memory and swap, thermal
and battery state, disks, network throughput, and the processes that matter (PixelBro, Ollama). Cheap to call every
few seconds: nothing here blocks except a short `pmset` call, which is cached for 15 s."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

PROJECT = Path(__file__).resolve().parent.parent
_net_prev: Dict[str, float] = {}
_disk_prev: Dict[str, float] = {}
_therm: Dict[str, Any] = {"at": 0.0, "v": {}}
_procs: Dict[int, psutil.Process] = {}


def _thermal() -> Dict[str, Any]:
    if time.time() - _therm["at"] < 15:
        return _therm["v"]
    out: Dict[str, Any] = {"state": "nominal", "cpu_speed_limit": 100}
    try:
        text = subprocess.run(["pmset", "-g", "therm"], capture_output=True, text=True, timeout=3).stdout
        for line in text.splitlines():
            if "CPU_Speed_Limit" in line:
                out["cpu_speed_limit"] = int(line.split("=")[-1].strip())
            if "thermal warning level" in line.lower() and "No thermal" not in line:
                out["state"] = line.split("=")[-1].strip() if "=" in line else "warning"
        if out["cpu_speed_limit"] < 100:
            out["state"] = "throttled"
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    _therm.update(at=time.time(), v=out)
    return out


def _rate(store: Dict[str, float], key: str, value: float, now: float) -> Optional[float]:
    prev, at = store.get(key), store.get(key + "@")
    store[key], store[key + "@"] = value, now
    if prev is None or at is None or now <= at:
        return None
    return max(0.0, (value - prev) / (now - at))


def _processes() -> List[Dict[str, Any]]:
    wanted = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        name = (p.info.get("name") or "").lower()
        cmd = " ".join(p.info.get("cmdline") or [])
        label = None
        if p.info["pid"] == os.getpid():
            label = "PixelBro node" if any("node_server" in a for a in sys.argv) else "PixelBro server"
        elif name == "ollama" or "ollama serve" in cmd or "ollama runner" in cmd:
            label = "Ollama"
        elif "ace_step" in cmd or "acestep" in cmd:
            label = "Music engine"
        elif "llama-server" in name:
            label = "llama.cpp"
        if label:
            wanted.append((label, p.info["pid"]))
    out: Dict[str, Dict[str, Any]] = {}
    for label, pid in wanted:
        proc = _procs.get(pid)
        try:
            if proc is None:
                proc = _procs[pid] = psutil.Process(pid)
                proc.cpu_percent(None)  # first call primes the counter
            mem = proc.memory_info().rss
            cpu = proc.cpu_percent(None)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            _procs.pop(pid, None)
            continue
        e = out.setdefault(label, {"name": label, "rss_gb": 0.0, "cpu_percent": 0.0, "count": 0})
        e["rss_gb"] += mem / 1073741824
        e["cpu_percent"] += cpu
        e["count"] += 1
    for pid in list(_procs):
        if not psutil.pid_exists(pid):
            _procs.pop(pid, None)
    return sorted(({**v, "rss_gb": round(v["rss_gb"], 2), "cpu_percent": round(v["cpu_percent"], 1)} for v in out.values()),
                  key=lambda x: -x["rss_gb"])


def snapshot() -> Dict[str, Any]:
    now = time.time()
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    gb = lambda b: round(b / 1073741824, 2)  # noqa: E731  (GiB, like the rest of PixelBro)
    try:
        load = [round(x, 2) for x in psutil.getloadavg()]
    except OSError:
        load = []
    disks = []
    seen = set()
    for label, path in (("System", "/"), ("PixelBro", str(PROJECT))):
        try:
            st = os.stat(path)
            if st.st_dev in seen:
                continue
            seen.add(st.st_dev)
            u = shutil.disk_usage(path)
            disks.append({"name": label, "total_gb": gb(u.total), "used_gb": gb(u.used), "free_gb": gb(u.free),
                          "percent": round(u.used / u.total * 100, 1) if u.total else 0})
        except OSError:
            pass
    io = psutil.disk_io_counters()
    net = psutil.net_io_counters()
    bat = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    return {
        "at": now,
        "uptime_sec": int(now - psutil.boot_time()),
        "cpu": {"percent": psutil.cpu_percent(None), "per_core": psutil.cpu_percent(None, percpu=True),
                "cores": psutil.cpu_count(logical=False), "threads": psutil.cpu_count(), "load": load},
        "memory": {"total_gb": gb(vm.total), "used_gb": gb(vm.total - vm.available), "available_gb": gb(vm.available),
                   "wired_gb": gb(getattr(vm, "wired", 0)), "active_gb": gb(getattr(vm, "active", 0)),
                   "inactive_gb": gb(getattr(vm, "inactive", 0)), "percent": vm.percent},
        "swap": {"total_gb": gb(sw.total), "used_gb": gb(sw.used), "percent": sw.percent},
        "thermal": _thermal(),
        "battery": {"percent": bat.percent, "plugged": bool(bat.power_plugged),
                    "minutes_left": (bat.secsleft // 60) if isinstance(bat.secsleft, int) and bat.secsleft > 0 else None} if bat else None,
        "disks": disks,
        "disk_io": {"read_mb_s": round((_rate(_disk_prev, "r", io.read_bytes, now) or 0) / 1e6, 2),
                    "write_mb_s": round((_rate(_disk_prev, "w", io.write_bytes, now) or 0) / 1e6, 2)} if io else None,
        "network": {"down_mb_s": round((_rate(_net_prev, "rx", net.bytes_recv, now) or 0) / 1e6, 3),
                    "up_mb_s": round((_rate(_net_prev, "tx", net.bytes_sent, now) or 0) / 1e6, 3)},
        "processes": _processes(),
    }


_server_cache: Dict[str, Any] = {"at": 0.0, "v": None}


def _os_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    import platform

    return f"{platform.system()} {platform.release()}"


def server_stats() -> Dict[str, Any]:
    """The machine PixelBro's brain runs on (the VPS), light enough for every telemetry tick (cached 2 s)."""
    now = time.time()
    if _server_cache["v"] and now - _server_cache["at"] < 2:
        return _server_cache["v"]
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    gb = lambda b: round(b / 1073741824, 2)  # noqa: E731
    try:
        load = [round(x, 2) for x in psutil.getloadavg()]
    except OSError:
        load = []
    try:
        du = shutil.disk_usage("/")
        disk = {"total_gb": gb(du.total), "used_gb": gb(du.used), "percent": round(du.used / du.total * 100, 1) if du.total else 0}
    except OSError:
        disk = {}
    net = psutil.net_io_counters()
    v = {
        "hostname": os.uname().nodename, "os": _os_name(), "uptime_sec": int(now - psutil.boot_time()),
        "cpu_percent": psutil.cpu_percent(None), "cores": psutil.cpu_count() or 0, "load": load,
        "total_gb": gb(vm.total), "used_gb": gb(vm.total - vm.available), "percent": vm.percent,
        "swap_used_gb": gb(sw.used), "swap_total_gb": gb(sw.total), "disk": disk,
        "net_down_mb_s": round((_rate(_net_prev, "srx", net.bytes_recv, now) or 0) / 1e6, 3),
        "net_up_mb_s": round((_rate(_net_prev, "stx", net.bytes_sent, now) or 0) / 1e6, 3),
        "pixelbro_rss_gb": round(psutil.Process().memory_info().rss / 1073741824, 2),
    }
    _server_cache.update(at=now, v=v)
    return v
