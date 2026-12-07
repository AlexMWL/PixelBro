"""One job on the GPU at a time. An 8 GB card can hold SDXL, or ACE-Step, or an Ollama model, but not two of them,
so taking the GPU for one engine first unloads the others."""

import asyncio
import logging
import shutil
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Optional

log = logging.getLogger("pixelbro_worker")


class GPU:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._evictors: Dict[str, Callable[[], Awaitable[None]]] = {}
        self._on_release: list = []
        self.busy: Optional[Dict[str, Any]] = None
        self.waiting = 0

    def register(self, engine: str, evict: Callable[[], Awaitable[None]]) -> None:
        self._evictors[engine] = evict

    def on_release(self, cb: Callable[[], Any]) -> None:
        self._on_release.append(cb)

    def locked(self) -> bool:
        return self._lock.locked()

    @asynccontextmanager
    async def use(self, engine: str, label: str) -> AsyncIterator[None]:
        self.waiting += 1
        try:
            await self._lock.acquire()
        finally:
            self.waiting -= 1
        try:
            for name, evict in self._evictors.items():
                if name != engine:
                    try:
                        await evict()
                    except Exception as exc:  # a failed unload must not block the job
                        log.warning("unloading %s failed: %s", name, exc)
            self.busy = {"engine": engine, "label": label, "since": time.time()}
            yield
        finally:
            self.busy = None
            self._lock.release()
            for cb in self._on_release:
                try:
                    res = cb()
                    if hasattr(res, "__await__"):
                        await res
                except Exception:
                    pass


gpu = GPU()


_STATIC: Dict[str, Any] = {}


def _cpu_name() -> str:
    import platform

    try:
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=3)
            if out.stdout.strip():
                return out.stdout.strip()
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or "CPU"


def _os_name() -> str:
    import platform

    if sys.platform == "win32":
        try:
            build = int(platform.version().split(".")[-1])
        except ValueError:
            build = 0
        return f"Windows {'11' if build >= 22000 else platform.release()}"
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    return platform.platform(terse=True)


def system_info() -> Dict[str, Any]:
    """The PC itself: CPU model and load, memory, OS (the hardware part is detected once)."""
    import socket

    import psutil

    if not _STATIC:
        _STATIC.update(cpu=_cpu_name(), cores=psutil.cpu_count(logical=False) or 0, threads=psutil.cpu_count() or 0,
                       os=_os_name(), host=socket.gethostname())
    vm = psutil.virtual_memory()
    return {**_STATIC, "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
            "ram_total_gb": round(vm.total / 1024**3, 1), "ram_used_gb": round((vm.total - vm.available) / 1024**3, 1)}


def gpu_info() -> Dict[str, Any]:
    """Name and memory of the GPU (torch first, nvidia-smi as a fallback)."""
    info: Dict[str, Any] = {"name": "", "vram_total_gb": 0.0, "vram_free_gb": 0.0, "driver": "", "backend": ""}
    smi = shutil.which("nvidia-smi")
    try:
        import torch

        # Without nvidia-smi only: asking torch would create a CUDA context in this process (~0.4 GB of VRAM held
        # for good) just to read stats
        if not smi and torch.cuda.is_available():
            free, total = torch.cuda.mem_get_info()
            props = torch.cuda.get_device_properties(0)
            info.update(name=props.name, vram_total_gb=round(total / 1024**3, 1), vram_free_gb=round(free / 1024**3, 1),
                        backend="cuda", compute=f"{props.major}.{props.minor}")
        elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            info.update(name="Apple GPU (MPS)", backend="mps")
    except Exception:
        pass
    if smi:
        try:
            out = subprocess.run(
                [smi, "--query-gpu=name,memory.total,memory.used,driver_version,utilization.gpu,temperature.gpu,power.draw,power.limit",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout.strip().splitlines()
            if out:
                fields = [p.strip() for p in out[0].split(",")]
                name, total, used, driver = fields[:4]
                info["driver"] = driver

                def num(i: int) -> Any:
                    try:
                        return round(float(fields[i]), 1)
                    except (IndexError, ValueError):
                        return None  # "[N/A]" on some laptops

                info.update(util_percent=num(4), temp_c=num(5), power_w=num(6), power_limit_w=num(7))
                info.update(name=name, backend="cuda")
                # nvidia-smi sees every process (Ollama, ACE-Step, games), torch only its own
                info["vram_total_gb"] = round(float(total) / 1024, 1)
                info["vram_free_gb"] = round((float(total) - float(used)) / 1024, 1)
        except Exception:
            pass
    return info
