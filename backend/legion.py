"""
The Legion: a Windows PC with an NVIDIA GPU (see legion_worker/) that takes generation jobs off the Mac.

Roles it can take (each switched on in Settings › Legion GPU helper):
  diffusion  images                       music      songs and movie scores
  coding     the coding specialist        reasoning  the deep-reasoning specialist
  standby    chat replies while the Mac's main model is unloaded for a heavy task
Video and movies stay on the Mac (its LTX engine is Apple-only). A job only goes to the Legion when it's paired,
online, not paused and has what the job needs; if it drops out, the Mac does the job itself. Jobs from private
chats stay on the Mac unless the Host allows otherwise.

Security: the worker serves HTTPS with its own certificate, which is pinned here at pairing (after the worker
proves it knows the pairing code, see `pair`); every request carries the code. The address must be on the local
network. The settings live in their own Host-only record, not in the admin-editable settings.
"""

import asyncio
import base64
import contextvars
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

import httpx

from .database import GENERATED_AUDIO_DIR, GENERATED_DIR, get_conn

SETTINGS_KEY = "legion"
DEFAULT_PORT = 6971
ROLES = ("diffusion", "music", "coding", "reasoning", "standby")
LLM_ROLES = ("coding", "reasoning", "standby")
# Fit fully in an 8 GB card (the Mac's own 14-30B specialists would spill into the PC's RAM and crawl)
DEFAULT_MODELS = {"coding": "qwen2.5-coder:7b", "reasoning": "deepseek-r1:8b", "standby": "qwen2.5:7b-instruct"}
HEALTH_TTL_SEC = 15.0
OFFLINE_TTL_SEC = 30.0  # a PC that's off is re-checked less often, so jobs don't keep waiting on a timeout
MAX_IMAGE_BYTES = 40 * 1024 * 1024
MAX_AUDIO_BYTES = 400 * 1024 * 1024
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,119}$")

# Remote jobs queue among themselves; they never wait for the Mac's heavy-task lock
lock = asyncio.Lock()
_health: Dict[str, Any] = {"at": 0.0, "data": None, "error": ""}
_ctx_cache: Dict[str, ssl.SSLContext] = {}


class LegionError(Exception):
    pass


# ------------------------------------------------------------------ this Mac's own identity
# The worker locks itself to this certificate after pairing: TLS then refuses any other device before it can send a
# request, even one that has the pairing code. The key stays in a file here (never in the database or its backups).
CLIENT_DIR = Path(__file__).resolve().parent.parent / "certs"
CLIENT_CERT = CLIENT_DIR / "legion_client.pem"
CLIENT_KEY = CLIENT_DIR / "legion_client.key"
_register: Dict[str, Any] = {"at": 0.0}


def ensure_client_identity() -> None:
    if CLIENT_CERT.exists() and CLIENT_KEY.exists():
        return
    CLIENT_DIR.mkdir(mode=0o700, exist_ok=True)
    exe = shutil.which("openssl") or "/usr/bin/openssl"
    key_tmp, cert_tmp = CLIENT_KEY.with_suffix(".key.tmp"), CLIENT_CERT.with_suffix(".pem.tmp")
    old_umask = os.umask(0o077)
    try:
        for newkey in (["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"], ["-newkey", "rsa:3072"]):
            r = subprocess.run([exe, "req", "-x509", *newkey, "-nodes", "-sha256", "-days", "3650",
                                "-subj", "/CN=PixelBro Mac", "-keyout", str(key_tmp), "-out", str(cert_tmp)],
                               capture_output=True, timeout=60)
            if r.returncode == 0 and key_tmp.exists() and cert_tmp.exists():
                break
        else:
            raise LegionError("Couldn't create this Mac's certificate for the PC (openssl failed).")
        os.chmod(key_tmp, 0o600)
        os.chmod(cert_tmp, 0o600)
        os.replace(key_tmp, CLIENT_KEY)
        os.replace(cert_tmp, CLIENT_CERT)
    finally:
        os.umask(old_umask)
        key_tmp.unlink(missing_ok=True)
        cert_tmp.unlink(missing_ok=True)
    _ctx_cache.clear()


def _with_identity(ctx: ssl.SSLContext) -> ssl.SSLContext:
    ensure_client_identity()
    ctx.load_cert_chain(str(CLIENT_CERT), str(CLIENT_KEY))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


async def register_client(cfg: Dict[str, Any], force: bool = False) -> bool:
    """Asks a paired worker that isn't locked yet to accept only this Mac from now on (rate-limited per device)."""
    key = "at:" + str(cfg.get("url"))
    if not force and time.time() - _register.get(key, 0.0) < 60:
        return False
    _register[key] = time.time()
    try:
        async with client(timeout=15.0, cfg=cfg) as c:
            r = await c.post("/v1/client-cert", json={"cert_pem": CLIENT_CERT.read_text(encoding="ascii")})
    except (httpx.HTTPError, OSError) as exc:
        print(f"[legion] couldn't lock the PC to this Mac: {exc}", flush=True)
        return False
    if r.status_code == 200:
        print("[legion] the PC now accepts only this Mac's certificate", flush=True)
        return True
    if r.status_code != 404:  # 404: an older worker that predates this
        print(f"[legion] the PC refused this Mac's certificate: HTTP {r.status_code}", flush=True)
    return False


# ------------------------------------------------------------------ settings (Host-only record)
def _defaults() -> Dict[str, Any]:
    return {"url": "", "token": "", "cert_pem": "", "name": "", "paired_at": 0,
            "roles": {r: True for r in ROLES}, "models": dict(DEFAULT_MODELS), "allow_private": False}


def get_config() -> Dict[str, Any]:
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    conn.close()
    cfg = _defaults()
    if row:
        try:
            saved = json.loads(row["value"])
            cfg.update({k: v for k, v in saved.items() if k in cfg})
        except (TypeError, ValueError):
            pass
    cfg["roles"] = {r: bool((cfg.get("roles") or {}).get(r, True)) for r in ROLES}
    models = cfg.get("models") or {}
    cfg["models"] = {r: (models.get(r) if _MODEL_RE.fullmatch(str(models.get(r) or "")) else DEFAULT_MODELS[r]) for r in LLM_ROLES}
    return cfg


def _save(cfg: Dict[str, Any]) -> None:
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (SETTINGS_KEY, json.dumps(cfg)))
    conn.commit()
    conn.close()
    _health.update(at=0.0, data=None, error="")
    _ctx_cache.clear()


def paired(cfg: Optional[Dict[str, Any]] = None) -> bool:
    cfg = cfg or get_config()
    return bool(cfg.get("url") and cfg.get("token") and cfg.get("cert_pem"))


def update_preferences(roles: Dict[str, Any], models: Dict[str, Any], allow_private: Optional[bool] = None) -> Dict[str, Any]:
    cfg = get_config()
    for r in ROLES:
        if r in (roles or {}):
            cfg["roles"][r] = bool(roles[r])
    for r in LLM_ROLES:
        m = str((models or {}).get(r) or "").strip()
        if m:
            if not _MODEL_RE.fullmatch(m):
                raise LegionError(f"'{m}' isn't a valid model name.")
            cfg["models"][r] = m
    if allow_private is not None:
        cfg["allow_private"] = bool(allow_private)
    _save(cfg)
    return cfg


def unpair() -> None:
    _save(_defaults())


# ------------------------------------------------------------------ address and pairing
def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


# Tailscale gives every machine on the tailnet an address here (IPv4 CGNAT range, IPv6 ULA); traffic to it is
# WireGuard-encrypted between the owner's own machines, so it counts like the home network.
_TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def is_tailnet(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in n for n in _TAILNET if n.version == a.version)


def _is_private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if is_tailnet(ip):
        return True
    return (a.is_private or a.is_link_local) and not a.is_loopback and not a.is_multicast and not a.is_unspecified


def parse_address(address: str, default_port: int = DEFAULT_PORT) -> str:
    """'192.168.1.40', '192.168.1.40:6971', 'legion.local' or 'https://…' -> https://host:port, on the local network
    or the tailnet (100.x.y.z) only."""
    raw = (address or "").strip()
    raw = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE).rstrip("/")
    m = re.fullmatch(r"(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.\-]+)(?::(\d{2,5}))?", raw)
    if not m:
        raise LegionError("Enter the PC's address, like 192.168.1.40 (shown at the end of setup on the PC).")
    host, port = m.group(1), int(m.group(2) or default_port)
    if not 1024 <= port <= 65535:
        raise LegionError("The port must be between 1024 and 65535.")
    bare = host.strip("[]")
    try:
        ipaddress.ip_address(bare)
        is_ip = True
    except ValueError:
        is_ip = False
    if is_ip:
        if not _is_private(bare):
            raise LegionError("That address isn't on your local network.")
    else:
        try:
            resolved = {i[4][0] for i in socket.getaddrinfo(bare, port, proto=socket.IPPROTO_TCP)}
        except OSError:
            raise LegionError(f"Couldn't find '{bare}' on the network. Try its IP address instead.")
        if not resolved or not all(_is_private(ip) for ip in resolved):
            raise LegionError("That name doesn't point to a device on your local network.")
    return f"https://{host}:{port}"


def _peer_cert(response: httpx.Response) -> Optional[bytes]:
    try:
        stream = response.extensions.get("network_stream")
        obj = stream.get_extra_info("ssl_object") if stream else None
        return obj.getpeercert(binary_form=True) if obj else None
    except Exception:
        return None


async def prove_and_pin(url: str, code: str) -> Tuple[bytes, str]:
    """(certificate DER, name) of the worker or node at `url`, trusted only after it proves it knows `code` with a
    proof bound to that exact certificate (see pair)."""
    token = normalize_code(code)
    if len(token) < 20:
        raise LegionError("That pairing code is too short.")
    nonce = secrets.token_hex(32)
    probe = ssl.create_default_context()
    probe.check_hostname = False
    probe.verify_mode = ssl.CERT_NONE
    _with_identity(probe)
    try:
        async with httpx.AsyncClient(verify=probe, timeout=10.0) as c:
            async with c.stream("POST", f"{url}/pair", json={"nonce": nonce}) as r:
                der = _peer_cert(r)
                body = await r.aread()
                status = r.status_code
    except httpx.HTTPError as exc:
        raise LegionError(f"Couldn't reach the device at {url}: {exc}")
    if status != 200 or not der:
        raise LegionError(f"The device answered unexpectedly (HTTP {status}).")
    try:
        data = json.loads(body)
    except ValueError:
        raise LegionError("The device's answer wasn't understood.")
    expected = hmac.new(token.encode(), bytes.fromhex(nonce) + hashlib.sha256(der).digest(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(data.get("proof") or "")):
        raise LegionError("The pairing code doesn't match the device's.")
    return der, str(data.get("name") or "")[:40]


async def pair(address: str, code: str) -> Dict[str, Any]:
    """Pairs with the worker. The connection starts unverified only to learn the worker's certificate; it's trusted
    only if the worker proves it knows the pairing code, with a proof bound to that exact certificate. The code is
    never sent until then."""
    url = parse_address(address)
    token = normalize_code(code)
    if len(token) < 20:
        raise LegionError("That pairing code is too short. It's the 8 groups of letters and numbers shown on the PC.")
    nonce = secrets.token_hex(32)
    probe = ssl.create_default_context()
    probe.check_hostname = False
    probe.verify_mode = ssl.CERT_NONE
    _with_identity(probe)  # a PC already locked to this Mac still lets it pair again
    try:
        async with httpx.AsyncClient(verify=probe, timeout=10.0) as c:
            async with c.stream("POST", f"{url}/pair", json={"nonce": nonce}) as r:
                der = _peer_cert(r)
                body = await r.aread()
                status = r.status_code
    except httpx.HTTPError as exc:
        if _refused_identity(exc):
            raise LegionError(LOCKED_TO_OTHER)
        raise LegionError(f"Couldn't reach the PC at {url}: is the worker running, and is the PC on the same network? ({exc})")
    if status == 429:
        raise LegionError("Too many pairing attempts. Wait a minute and try again.")
    if status != 200 or not der:
        raise LegionError(f"The PC answered unexpectedly (HTTP {status}). Is that the PixelBro worker?")
    try:
        data = json.loads(body)
    except ValueError:
        raise LegionError("The PC's answer wasn't understood.")
    expected = hmac.new(token.encode(), bytes.fromhex(nonce) + hashlib.sha256(der).digest(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(data.get("proof") or "")):
        raise LegionError("The pairing code doesn't match the one shown on the PC.")
    cfg = get_config()
    cfg.update(url=url, token=token, cert_pem=ssl.DER_cert_to_PEM_cert(der), name=str(data.get("name") or "Legion")[:40],
               paired_at=int(time.time()))
    _save(cfg)
    health = await status_snapshot(refresh=True)
    if not health.get("online"):
        unpair()
        raise LegionError(f"Paired, but the PC refused the code afterwards: {health.get('error') or 'unknown error'}")
    return health


# ------------------------------------------------------------------ talking to it
def _ssl_context(pem: str) -> ssl.SSLContext:
    key = hashlib.sha256(pem.encode()).hexdigest()
    ctx = _ctx_cache.get(key)
    if ctx is None:
        ctx = ssl.create_default_context(cadata=pem)
        ctx.check_hostname = False  # the pinned certificate itself is the identity, whatever address it's reached at
        _with_identity(ctx)
        _ctx_cache[key] = ctx
    return ctx


def client_kwargs(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or get_config()
    return {"verify": _ssl_context(cfg["cert_pem"]), "headers": {"Authorization": f"Bearer {cfg['token']}"}}


def client(timeout: Any = 20.0, cfg: Optional[Dict[str, Any]] = None) -> httpx.AsyncClient:
    cfg = cfg or get_config()
    return httpx.AsyncClient(base_url=cfg["url"], timeout=timeout, **client_kwargs(cfg))


def ollama_base(cfg: Optional[Dict[str, Any]] = None) -> str:
    return (cfg or get_config())["url"] + "/ollama"


async def status_snapshot(refresh: bool = False) -> Dict[str, Any]:
    """{paired, online, name, url, paused, gpu, busy, models, …} (cached for a few seconds)."""
    cfg = get_config()
    base = {"paired": paired(cfg), "url": cfg.get("url", ""), "name": cfg.get("name") or "Legion",
            "roles": cfg["roles"], "models": cfg["models"], "allow_private": cfg["allow_private"], "online": False}
    if not base["paired"]:
        return base
    now = time.time()
    ttl = HEALTH_TTL_SEC if _health["data"] else OFFLINE_TTL_SEC
    if refresh or now - _health["at"] > ttl:
        try:
            async with client(timeout=httpx.Timeout(6.0, connect=2.5), cfg=cfg) as c:
                r = await c.get("/v1/health")
            if r.status_code == 200:
                _health.update(at=now, data=r.json(), error="")
                if _health["data"].get("client_cert") is False and await register_client(cfg):
                    _health["data"]["client_cert"] = True
            else:
                detail = ""
                try:
                    detail = r.json().get("detail", "")
                except ValueError:
                    pass
                _health.update(at=now, data=None, error=detail or f"HTTP {r.status_code}")
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            _health.update(at=now, data=None, error=_friendly(exc))
            if await rediscover(cfg):
                return await status_snapshot(refresh=True)
        except httpx.HTTPError as exc:
            _health.update(at=now, data=None, error=_friendly(exc))
    data = _health["data"]
    if not data:
        return {**base, "error": _health["error"] or "Not reachable"}
    return {**base, "online": True, "health": data, "paused": bool(data.get("paused"))}


REDISCOVER_EVERY_SEC = 120.0
_rediscover: Dict[str, Any] = {"at": 0.0, "lock": None}


def _local_subnets(target_host: str) -> list:
    """The Mac's own /24 network(s) on the LAN, found from the interface that would reach the old address."""
    nets = set()
    for probe in {target_host, "10.255.255.255", "192.168.255.255"}:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((probe, 9))  # UDP connect sends nothing; it just picks the outgoing interface
                ip = s.getsockname()[0]
        except OSError:
            continue
        if _is_private(ip):
            nets.add(ipaddress.ip_network(f"{ip}/24", strict=False))
    return sorted(nets, key=str)


async def _probe(host: str, port: int, cfg: Dict[str, Any]) -> bool:
    """True only if host:port presents the pinned certificate and accepts our token."""
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=0.8)
        w.close()
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        async with httpx.AsyncClient(base_url=f"https://{host}:{port}", timeout=httpx.Timeout(5.0, connect=2.0),
                                     **client_kwargs(cfg)) as c:
            r = await c.get("/v1/health")
        return r.status_code == 200
    except httpx.HTTPError:
        return False


async def rediscover(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """The PC got a new address from the router (DHCP): find the paired worker on the LAN by its pinned
    certificate and saved token, and save the new address. Rate-limited; returns True if the address changed."""
    cfg = cfg or get_config()
    if not paired(cfg):
        return False
    if _rediscover["lock"] is None:
        _rediscover["lock"] = asyncio.Lock()
    async with _rediscover["lock"]:
        if time.time() - _rediscover["at"] < REDISCOVER_EVERY_SEC:
            return False
        _rediscover["at"] = time.time()
        m = re.fullmatch(r"https://(\[[^\]]+\]|[^:/]+):(\d+)", cfg["url"])
        if not m:
            return False
        old_host, port = m.group(1), int(m.group(2))
        try:
            old_ip = socket.gethostbyname(old_host.strip("[]"))
        except OSError:
            old_ip = ""
        hosts = [str(h) for net in _local_subnets(old_ip or "10.0.0.1") for h in net.hosts() if str(h) != old_ip]
        sem = asyncio.Semaphore(64)

        async def check(h: str) -> Optional[str]:
            async with sem:
                return h if await _probe(h, port, cfg) else None

        found = next((h for h in await asyncio.gather(*(check(h) for h in hosts)) if h), None)
        if not found:
            return False
        fresh = get_config()
        if fresh.get("cert_pem") != cfg["cert_pem"]:
            return False  # re-paired meanwhile
        fresh["url"] = f"https://{found}:{port}"
        _save(fresh)
        print(f"[legion] worker moved: {cfg['url']} -> {fresh['url']}", flush=True)
        return True


def _update_available(h: Dict[str, Any]) -> bool:
    try:
        from . import legion_update

        return bool(h) and legion_update.update_available(h)
    except Exception:
        return False


# ------------------------------------------------------------------ the other machines' load, shown on the PC's dashboard
HOST_PUSH_SEC = 4.0
_cpu_model: Dict[str, str] = {}


def _cpu_name() -> str:
    """This machine's processor, as the OS names it ("AMD EPYC Processor", "Apple M1 Pro")."""
    if "v" not in _cpu_model:
        name = ""
        try:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.lower().startswith("model name"):
                    name = line.split(":", 1)[1].strip()
                    break
        except OSError:
            pass
        if not name:
            try:
                name = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True,
                                      timeout=3).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
        _cpu_model["v"] = re.sub(r"\s*\(with [^)]*\)", "", name)[:40]
    return _cpu_model["v"]


def _activity(rt: Any) -> str:
    return rt.heavy_label or ("" if rt.bus_state in ("IDLE", "MAIN_READY") or rt.bus_state.endswith("_READY")
                              else rt.bus_state.replace("_", " ").lower())


def _this_machine(role: str) -> Dict[str, Any]:
    import psutil

    from .runtime_manager import runtime_manager as rt

    vm = psutil.virtual_memory()
    gb = 1024 ** 3
    try:
        load1 = round(os.getloadavg()[0], 2)
    except OSError:
        load1 = None
    out = {
        "role": role,
        "name": "PixelBro server" if role == "server" else (socket.gethostname().split(".")[0][:40] or "Mac"),
        "chip": _cpu_name() or ("" if role == "server" else "Apple silicon"),
        "cores": psutil.cpu_count() or 0,
        "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
        "load1": load1,
        "ram_total_gb": round(vm.total / gb, 1),
        "ram_used_gb": round((vm.total - vm.available) / gb, 1),
        "online": True,
    }
    if role == "server":
        try:
            from .hardware import _os_name

            out["os"] = _os_name()[:40]
        except Exception:
            pass
        out["activity"] = ""
        out["slots"] = []
    else:
        out["activity"] = str(_activity(rt))[:80]
        out["slots"] = list(rt.active_slots())[:6] if hasattr(rt, "active_slots") else []
    return out


def _mac_machine() -> Dict[str, Any]:
    """The primary Mac node as the server last saw it (its health check's telemetry; never waits)."""
    from . import cluster, network

    h = cluster.hud_health()
    if not h:
        name = next((m.get("name") for m in network.macs()), "") or "Mac"
        return {"role": "mac", "name": str(name)[:40], "online": False}
    t = h.get("telemetry") or {}
    um = t.get("unified_memory") or {}
    slots = t.get("active_slots") or []
    heavy = str(t.get("heavy_task") or "")
    bus = str(t.get("bus_state") or "")
    activity = heavy or ("" if not bus or bus in ("IDLE", "MAIN_READY") or bus.endswith("_READY") else bus.replace("_", " ").lower())
    return {
        "role": "mac", "online": True,
        "name": str(h.get("_name") or "Mac")[:40],
        "chip": str(t.get("chip") or "Apple silicon")[:40],
        "cores": int(t.get("cpu_cores") or 0),
        "cpu_percent": t.get("cpu_percent"),
        "load1": t.get("load1"),
        "ram_total_gb": um.get("total_gb"), "ram_used_gb": um.get("used_gb"),
        "models_gb": round(sum(float(r.get("memory_gb") or 0) for r in (t.get("resident_models") or []) if isinstance(r, dict)), 1),
        "activity": activity[:80],
        "slots": [str(x)[:20] for x in slots[:6]],
    }


def _host_stats() -> Dict[str, Any]:
    """What the PC's dashboard shows besides itself, one entry per machine with its role: on the VPS brain the server
    itself and the Mac node; on a Mac running everything, just the Mac. The flat fields are the first machine, for
    workers older than 1.9.3 that show only one."""
    from . import cluster

    machines = [_this_machine("server"), _mac_machine()] if cluster.is_brain() else [_this_machine("mac")]
    return {**{k: v for k, v in machines[0].items() if k != "role"}, "machines": machines}


async def host_stats_loop() -> None:
    """Sends the Mac's CPU and memory load to the paired PC every few seconds for its dashboard. Backs off while
    the PC is unreachable, and almost stops for an older worker that doesn't take them."""
    import psutil

    psutil.cpu_percent(interval=None)  # the first reading is meaningless
    pause = HOST_PUSH_SEC
    while True:
        await asyncio.sleep(pause)
        cfg = get_config()
        if not paired(cfg):
            pause = 30.0
            continue
        try:
            stats = await asyncio.to_thread(_host_stats)
            async with client(timeout=httpx.Timeout(5.0, connect=2.5), cfg=cfg) as c:
                r = await c.post("/v1/host", json=stats)
            pause = HOST_PUSH_SEC if r.status_code == 200 else 300.0 if r.status_code == 404 else 30.0
        except (httpx.HTTPError, OSError):
            pause = 30.0
        except Exception as exc:
            print(f"[legion] host stats: {exc}", flush=True)
            pause = 60.0


HUD_TTL_SEC = 5.0
_hud_refresh: Dict[str, Any] = {"task": None}


def hud_snapshot() -> Dict[str, Any]:
    """The Legion's hardware and live load for the HUD (telemetry asks every couple of seconds). Returns the last
    known state at once and refreshes it in the background, so telemetry never waits on the network. No address."""
    cfg = get_config()
    if not paired(cfg):
        return {"paired": False}
    age = time.time() - _health["at"]
    ttl = HUD_TTL_SEC if _health["data"] else OFFLINE_TTL_SEC
    task = _hud_refresh["task"]
    if age > ttl and (task is None or task.done()):
        try:
            _hud_refresh["task"] = asyncio.get_running_loop().create_task(status_snapshot(refresh=True))
        except RuntimeError:
            pass
    h = _health["data"] or {}
    return {
        "paired": True,
        "online": bool(h),
        "checking": not h and _health["at"] == 0,  # no answer yet since PixelBro started
        "name": cfg.get("name") or "Legion",
        "roles": cfg.get("roles") or {},  # the jobs it takes first (Models page: where each job runs)
        "paused": bool(h.get("paused")),
        "error": "" if h else (_health["error"] or "Checking…"),
        "gpu": h.get("gpu") or {},
        "system": h.get("system") or {},
        "busy": h.get("busy"),
        "waiting": h.get("waiting", 0),
        "update_available": _update_available(h),
        "loaded": {
            "image": (h.get("image") or {}).get("model", ""),
            "image_offload": bool((h.get("image") or {}).get("cpu_offload")),
            "music": bool((h.get("music") or {}).get("running")),
            "ollama": (h.get("ollama") or {}).get("loaded") or [],
        },
    }


LOCKED_TO_OTHER = ("The PC only accepts the Mac it was paired with, and refused this one. To pair again, make a new "
                   "pairing code on the PC (rerun setup.ps1 with -NewPairingCode).")


def _refused_identity(exc: Exception) -> bool:
    text = str(exc).upper()
    if isinstance(exc, (httpx.ReadError, httpx.RemoteProtocolError)) and (not text.strip() or "DISCONNECTED" in text):
        return True  # TLS 1.3: the refusal arrives as a hang-up right after the handshake, often with no message
    return "VERIFY_FAILED" not in text and any(s in text for s in ("CERTIFICATE_REQUIRED", "BAD_CERTIFICATE",
                                                                    "UNKNOWN_CA", "CERTIFICATE_UNKNOWN"))


def _friendly(exc: Exception) -> str:
    text = str(exc) or type(exc).__name__
    if _refused_identity(exc):
        return LOCKED_TO_OTHER
    if "CERTIFICATE_VERIFY_FAILED" in text or "certificate" in text.lower():
        return "The PC's certificate changed (was the worker reinstalled?). Pair it again."
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "Offline (the PC is off, asleep, or the worker isn't running)"
    return text[:200]


# Uncensored (abliterated) builds of the worker text models: used as soon as a worker has downloaded one (its tier
# lists them since 2026-11-25), the original until then, so nothing breaks while the download runs
UNCENSORED_TEXT = {
    "qwen2.5:7b-instruct": "huihui_ai/qwen2.5-abliterate:7b", "qwen2.5:14b": "huihui_ai/qwen2.5-abliterate:14b",
    "deepseek-r1:8b": "huihui_ai/deepseek-r1-abliterated:8b", "deepseek-r1:14b": "huihui_ai/deepseek-r1-abliterated:14b",
}
_text_pick: Dict[tuple, str] = {}  # (node id, role) -> the text model _able found on that worker


def text_model(cfg: Dict[str, Any], h: Dict[str, Any], role: str) -> str:
    """The worker's model for a text role: its uncensored build when installed, else the configured one ('' if
    neither is there)."""
    configured = str(cfg["models"][role])
    models = (h.get("ollama") or {}).get("models") or []
    for name in (UNCENSORED_TEXT.get(configured, configured), configured):
        if _model_installed(name, models):
            return name
    return ""


def _model_installed(name: str, models: list) -> bool:
    def norm(n: str) -> str:
        return n if ":" in n else f"{n}:latest"
    have = {norm(str(m.get("name") or "")) for m in models if isinstance(m, dict)}
    return norm(name) in have


# ------------------------------------------------------------------ the helper pool (every worker device)
# "The Legion" in the orchestrator means the worker device chosen for this request: ready_for() picks the best one
# that's online and able (an idle one first) and remembers it for the rest of the request (a context variable, so
# concurrent requests each keep their own); slot_cfg, device_name, lock, can_edit and generate_* then use it.
_chosen: contextvars.ContextVar = contextvars.ContextVar("pixelbro_worker", default="legion")
_node_locks: Dict[str, asyncio.Lock] = {"legion": lock}


def node_lock(node_id: str) -> asyncio.Lock:
    if node_id not in _node_locks:
        _node_locks[node_id] = asyncio.Lock()
    return _node_locks[node_id]


class _PoolLock:
    """`legion.lock`: the queue of the worker device chosen for this request."""

    def locked(self) -> bool:
        return node_lock(_chosen.get()).locked()

    def __init__(self) -> None:
        self._held: Dict[Any, list] = {}  # task -> the device locks it holds (innermost last)

    async def __aenter__(self) -> None:
        lk = node_lock(_chosen.get())
        await lk.acquire()
        self._held.setdefault(asyncio.current_task(), []).append(lk)

    async def __aexit__(self, *exc: Any) -> None:
        task = asyncio.current_task()
        held = self._held.get(task) or []
        held.pop().release()
        if not held:
            self._held.pop(task, None)


pool_lock = _PoolLock()
lock = pool_lock  # what the orchestrator and the studio queue on (the chosen device's own lock)


def cfg_for(node_id: Optional[str] = None) -> Dict[str, Any]:
    """The worker config for a node id (default: this request's chosen worker; "legion" is the Legion)."""
    nid = node_id or _chosen.get()
    if nid and nid != "legion":
        from . import network

        n = network.get(nid)
        if n:
            return n
    return {**get_config(), "id": "legion"}


def _able(cfg: Dict[str, Any], h: Dict[str, Any], role: str, private: bool, model_id: str,
          length_sec: Optional[float] = None) -> bool:
    if not cfg["roles"].get(role) or (private and not cfg.get("allow_private")) or not h or h.get("paused"):
        return False
    from . import device_tiers

    # The device's hardware tier: a job its hardware can't run is never sent to it (backend/device_tiers.py)
    if not device_tiers.allows(h, role, model_id, length_sec)[0]:
        return False
    if role == "diffusion":
        img = h.get("image") or {}
        if not img.get("ready"):
            return False
        # A tiered device draws with its own picture model when it lacks the configured one (a 4 GB card has SD
        # Turbo instead of SDXL); an older one must have the exact model
        return not model_id or model_id in (img.get("models") or []) or bool(h.get("caps"))
    if role == "music":
        return bool((h.get("music") or {}).get("ready")) and music_model_ok(h, model_id)
    ol = h.get("ollama") or {}
    pick = text_model(cfg, h, role) if ol.get("ready") else ""
    if pick:
        _text_pick[(cfg.get("id", "legion"), role)] = pick
    return bool(pick)


def music_model_ok(h: Dict[str, Any], model_id: str) -> bool:
    """Can this worker render songs with `model_id`? Workers that list their song models are checked against the
    list; older ones only have the 2B models (the XL ones need 12 GB+ of GPU memory, more than the Legion's 8 GB),
    so an XL song stays on the Mac instead of being quietly made with a smaller model."""
    if not model_id:
        return True
    models = (h.get("music") or {}).get("models")
    if isinstance(models, list):
        return model_id in models
    return "-xl-" not in model_id


async def ready_for(role: str, private: bool = False, model_id: str = "", length_sec: Optional[float] = None) -> bool:
    """Should this job go to a worker device right now? Picks the best one and remembers it for this request:
    idle first, then one that has the exact model, then the more capable hardware tier (the Legion before extras
    among equals). `model_id`: for images and songs, the model wanted; `length_sec`: a song's length (checked
    against what the device's tier allows)."""
    if role not in ROLES:
        return False
    from . import device_tiers, network

    able = []
    for cfg in network.workers():
        h = await network.health(cfg) or {}
        if _able(cfg, h, role, private, model_id, length_sec):
            able.append((cfg, h))
    if not able:
        return False
    able.sort(key=lambda ch: (node_lock(ch[0]["id"]).locked(), not device_tiers.has_model(ch[1], role, model_id),
                              -device_tiers.rank(ch[1])))
    _chosen.set(able[0][0]["id"])
    return True


async def why_not(role: str, model_id: str = "", length_sec: Optional[float] = None) -> str:
    """Why no worker device can take this job (for the insufficient-hardware reply), '' if none is set up."""
    from . import device_tiers, network

    reasons = []
    for cfg in network.workers():
        h = await network.health(cfg)
        if h:
            ok, why = device_tiers.allows(h, role, model_id, length_sec)
            if not ok:
                reasons.append(why)
    return device_tiers.best_reason(reasons)


async def _legion_ready_for(role: str, private: bool = False, model_id: str = "") -> bool:
    """The Legion alone (kept for reference by older callers)."""
    if role not in ROLES:
        return False
    cfg = get_config()
    if not paired(cfg) or not cfg["roles"].get(role) or (private and not cfg.get("allow_private")):
        return False
    snap = await status_snapshot()
    h = snap.get("health") or {}
    if not snap.get("online") or snap.get("paused"):
        return False
    if role == "diffusion":
        img = h.get("image") or {}
        return bool(img.get("ready")) and (not model_id or model_id in (img.get("models") or []))
    if role == "music":
        return bool((h.get("music") or {}).get("ready"))
    ol = h.get("ollama") or {}
    return bool(ol.get("ready")) and _model_installed(cfg["models"][role], ol.get("models") or [])


def slot_cfg(role: str, base: Dict[str, Any]) -> Dict[str, Any]:
    """The Mac's slot settings with the chosen worker's model for text roles, marked so runtime_manager routes the
    call there."""
    cfg = cfg_for()
    out = {**base, "_legion": True, "_node": cfg.get("id", "legion")}
    if role in LLM_ROLES:
        out["model_id"] = _text_pick.get((cfg.get("id", "legion"), role)) or cfg["models"][role]
        out["provider"] = "ollama"
        # Context that fits beside a 7-8B model in 8 GB of VRAM
        out["ctx_size"] = min(int(base.get("ctx_size") or 8192), 16384)
    return out


def device_name(node_id: Optional[str] = None) -> str:
    return cfg_for(node_id).get("name") or "Legion"


def _unreachable(error: str) -> Dict[str, Any]:
    return {"ok": False, "error": error, "legion_unreachable": True}


STALL_SEC = {"image": 180.0, "music": 15 * 60.0}  # no progress for this long while running: give up, the Mac redoes it


STALL_SEC["video"] = 20 * 60.0
MAX_VIDEO_BYTES = 1024 * 1024 * 1024


async def _run_job(path: str, body: Dict[str, Any], on_event: Callable[[Dict[str, Any]], Any],
                   timeout_sec: float, cfg: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """Posts a job, follows its NDJSON events, and fetches the result. Returns (final event, result bytes).
    The PC keeps sending heartbeats even if the job itself has died (a native crash freezes only its thread), so a
    running job that stops making progress counts as failed and the Mac does it instead."""
    cfg = cfg or get_config()
    who = cfg.get("name") or "Legion"
    kind_of = "image" if path.endswith("image") else "video" if path.endswith("video") else "music"
    started = time.time()
    stall = STALL_SEC[kind_of]
    last_progress = time.time()
    waiting = False  # queued behind another job on the PC: no progress is expected yet
    done: Dict[str, Any] = {}
    try:
        async with client(timeout=httpx.Timeout(60.0, connect=8.0), cfg=cfg) as c:
            async with c.stream("POST", path, json=body) as r:
                if r.status_code == 503:
                    return _unreachable(f"The {who} is paused."), None
                if r.status_code != 200:
                    text = (await r.aread()).decode("utf-8", "replace")[:300]
                    return {"ok": False, "error": f"The {who} refused the job (HTTP {r.status_code}): {text}"}, None
                async for line in r.aiter_lines():
                    if time.time() - started > timeout_sec:
                        return {"ok": False, "error": f"The {who} took too long."}, None
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    kind = ev.get("event")
                    if kind == "queued":
                        waiting = True
                    elif kind not in ("ping", None):
                        waiting = False
                        last_progress = time.time()
                    if not waiting and time.time() - last_progress > stall:
                        print(f"[legion] job on {path} at the {who} made no progress for {int(stall)}s", flush=True)
                        return {"ok": False, "error": f"The {who} stopped making progress on this job."}, None
                    if kind == "done":
                        done = ev
                        break
                    if kind == "error":
                        return {"ok": False, "error": f"On the {who}: {ev.get('error')}"}, None
                    if kind != "ping":
                        res = on_event(ev)
                        if hasattr(res, "__await__"):
                            await res
            if not done.get("result"):
                return _unreachable(f"The {who} stopped before finishing."), None
            limit = {"image": MAX_IMAGE_BYTES, "video": MAX_VIDEO_BYTES}.get(kind_of, MAX_AUDIO_BYTES)
            got = await c.get(f"/v1/results/{done['result']}", timeout=httpx.Timeout(300.0, connect=8.0))
            if got.status_code != 200 or len(got.content) > limit:
                return {"ok": False, "error": f"Couldn't fetch the result from the {who} (HTTP {got.status_code})."}, None
            return {"ok": True, **done}, got.content
    except httpx.HTTPError as exc:
        return _unreachable(_friendly(exc)), None


async def fetch_logs() -> Dict[str, Any]:
    """The end of the worker's own logs on the PC (worker 1.6.0+)."""
    async with client(timeout=15.0) as c:
        r = await c.get("/v1/logs")
    if r.status_code == 404:
        raise LegionError("The worker on the PC is too old to send its logs (update it first).")
    if r.status_code != 200:
        raise LegionError(f"The PC refused (HTTP {r.status_code}).")
    return r.json()


EDIT_MIN_VERSION = (1, 1, 0)  # 1.0.0 could edit but overfilled the 8 GB card with the ControlNet and stalled


def _version(text: Any) -> Tuple[int, ...]:
    try:
        return tuple(int(x) for x in str(text).split(".")[:3])
    except ValueError:
        return (0,)


def can_edit() -> bool:
    """The chosen worker can edit pictures (an older worker only draws from text)."""
    from . import network

    data = network.cached_health(_chosen.get()) or {}
    return bool((data.get("image") or {}).get("edit")) and _version(data.get("version")) >= EDIT_MIN_VERSION


def _edit_payload(path: str) -> str:
    """The picture to edit, base64: as it is when small, else re-encoded to fit the worker's limits."""
    import io

    from PIL import Image, ImageOps

    raw = Path(path).read_bytes()
    with Image.open(io.BytesIO(raw)) as im:
        fmt = im.format
        if fmt in ("PNG", "JPEG", "WEBP") and len(raw) <= 8 * 1024 * 1024 and max(im.size) <= 2048:
            return base64.b64encode(raw).decode()
        img = ImageOps.exif_transpose(im).convert("RGB")
    img.thumbnail((2048, 2048), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=93)
    return base64.b64encode(buf.getvalue()).decode()


async def generate_image(slot: Dict[str, Any], prompt: str, negative_prompt: str = "",
                         on_preview: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
                         init_image: str = "", strength: float = 0.5, edit_mode: str = "edit",
                         region: Optional[list] = None, keep_layout: bool = True,
                         cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Same result shape as RuntimeManager.generate_image (the image lands in static/generated/). `init_image`:
    edit that picture instead of drawing from scratch. `cfg`: another paired device (a Mac node), else the worker the
    slot was routed to."""
    cfg = cfg or cfg_for(slot.get("_node"))
    who = cfg.get("name") or "Legion"
    slot = _fit_image_slot(slot, cfg)
    filename = f"pixelbro_gen_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}.png"
    draft = GENERATED_DIR / filename.replace(".png", "_draft.jpg")
    want_draft = on_preview is not None and slot.get("draft_preview", True)

    async def on_event(ev: Dict[str, Any]) -> None:
        if ev.get("event") == "draft" and want_draft and ev.get("jpeg"):
            try:
                tmp = draft.with_name(draft.name + ".tmp")
                tmp.write_bytes(base64.b64decode(ev["jpeg"]))
                os.replace(tmp, draft)
                os.chmod(draft, 0o644)
                res = on_preview(f"/static/generated/{draft.name}", {"step": ev.get("step"), "steps": ev.get("steps")})
                if hasattr(res, "__await__"):
                    await res
            except Exception:
                pass

    body = {"model_id": slot.get("model_id"), "provider": slot.get("provider"), "prompt": prompt, "negative_prompt": negative_prompt,
            "steps": int(slot.get("steps", 4)), "guidance_scale": float(slot.get("guidance_scale", 0.0)),
            "width": int(slot.get("width", 768)), "height": int(slot.get("height", 768)),
            "seed": int(slot.get("seed", -1)), "draft": bool(want_draft),
            "refine_size": int(slot.get("refine_size") or 0)}
    if init_image:
        body.update(init_image=await asyncio.to_thread(_edit_payload, init_image), strength=float(strength),
                    edit_mode=edit_mode if edit_mode in ("colorize", "add") else "edit", keep_layout=bool(keep_layout),
                    **({"region": [float(v) for v in region[:4]]} if edit_mode == "add" and region else {}))
    t0 = time.time()
    try:
        # An edit that stalls (say, the PC is short of video memory) falls back to the Mac sooner
        final, data = await _run_job("/v1/image", body, on_event, timeout_sec=(8 if init_image else 15) * 60, cfg=cfg)
    finally:
        draft.unlink(missing_ok=True)
    if not final.get("ok"):
        return final
    if not data or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"ok": False, "error": f"The {who} sent back something that isn't a PNG image."}
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    out = GENERATED_DIR / filename
    out.write_bytes(data)
    os.chmod(out, 0o644)
    return {"ok": True, "engine": cfg.get("kind") or "worker", "device": who, "image_url": f"/static/generated/{filename}",
            "model_id": slot.get("model_id"), "elapsed_sec": round(time.time() - t0, 2), "output_path": str(out)}


def _fit_image_slot(slot: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The picture job as this device can draw it: its own model when it lacks the configured one, and no bigger
    than its hardware tier allows (a 4 GB card or an 8 GB Mac draws at 512 px)."""
    from . import device_tiers, network

    h = network.cached_health(cfg.get("id") or "legion") or {}
    if not h:
        return slot
    out = dict(slot)
    model = device_tiers.pick_model(h, "diffusion", str(slot.get("model_id") or ""))
    if model != slot.get("model_id"):
        print(f"[network] the {cfg.get('name') or 'device'} draws with {model} (it doesn't have {slot.get('model_id')})", flush=True)
        out["model_id"] = model
        if model == "stabilityai/sd-turbo":
            out.update(steps=min(int(slot.get("steps") or 4), 4), guidance_scale=0.0, refine_size=0)
    cap = device_tiers.max_px(h)
    w, hgt = int(out.get("width") or 768), int(out.get("height") or 768)
    if cap and max(w, hgt) > cap:
        scale = cap / max(w, hgt)
        out["width"], out["height"] = max(256, int(w * scale) // 64 * 64), max(256, int(hgt * scale) // 64 * 64)
        out["refine_size"] = 0
    return out


async def warm_music(model_id: str, node_id: Optional[str] = None) -> None:
    """Asks the worker to start its music engine now (worker 1.8.0+; older ones answer 404, which is fine): on an
    8 GB card the engine takes minutes to load, so it loads while the lyrics are being written elsewhere."""
    cfg = cfg_for(node_id)
    try:
        async with client(timeout=httpx.Timeout(8.0, connect=3.0), cfg=cfg) as c:
            r = await c.post("/v1/music/warm", json={"model_id": model_id})
        if r.status_code == 200:
            print(f"[legion] music engine on the {cfg.get('name') or 'Legion'}: {r.json().get('state')}", flush=True)
    except httpx.HTTPError:
        pass


def warm_music_soon(model_id: str) -> None:
    """Fire-and-forget warm_music for the worker chosen for this request, unless that worker is also the one writing
    the lyrics (no Mac online): then warming would make the lyrics wait for the engine to load."""
    node = _chosen.get()

    async def go() -> None:
        from . import cluster

        if cluster.is_brain() and not await cluster.online_mac():
            return
        await warm_music(model_id, node)

    try:
        asyncio.get_running_loop().create_task(go())
    except RuntimeError:
        pass


async def generate_music(slot: Dict[str, Any], caption: str, lyrics: str, duration_sec: int,
                         on_stage: Optional[Callable[[str], Any]] = None,
                         cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Same result shape as MusicEngine.generate (the song lands in static/generated_audio/ as AAC). The Legion sends
    WAV (converted here); the Mac node sends the finished AAC."""
    cfg = cfg or cfg_for(slot.get("_node"))
    who = cfg.get("name") or "Legion"
    from . import device_tiers, network
    from .music import MusicEngine

    h = network.cached_health(cfg.get("id") or "legion") or {}
    wanted = str(slot.get("model_id") or "acestep-v15-turbo")
    model = device_tiers.pick_model(h, "music", wanted) if h else wanted
    if model != wanted:
        print(f"[network] the {who} makes the song with {model} (it doesn't have {wanted})", flush=True)
        slot = {**slot, "model_id": model}

    async def on_event(ev: Dict[str, Any]) -> None:
        if ev.get("event") == "stage" and on_stage:
            res = on_stage(str(ev.get("stage") or ""))
            if hasattr(res, "__await__"):
                await res

    from .music import effective_steps

    opts = {k: slot.get(k) for k in ("inference_steps", "guidance_scale", "seed", "vocal_language", "infer_method",
                                     "bpm", "key_scale", "time_signature", "thinking") if slot.get(k) not in (None, "")}
    opts["inference_steps"] = effective_steps(str(slot.get("model_id") or "acestep-v15-turbo"), opts.get("inference_steps"))
    from .music import sampler

    opts["infer_method"] = sampler(str(slot.get("model_id") or "acestep-v15-turbo"), opts.get("infer_method"))
    body = {"caption": caption, "lyrics": lyrics, "duration_sec": int(duration_sec),
            "model_id": slot.get("model_id", "acestep-v15-turbo"), "options": opts}
    t0 = time.time()
    final, data = await _run_job("/v1/music", body, on_event, timeout_sec=65 * 60, cfg=cfg)  # XL songs on a Mac node
    if not final.get("ok"):
        return final
    GENERATED_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    stem = f"pixelbro_song_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}"
    if data and data[4:8] == b"ftyp":  # already AAC (.m4a)
        out = GENERATED_AUDIO_DIR / f"{stem}.m4a"
        out.write_bytes(data)
        os.chmod(out, 0o644)
        return {"ok": True, "filename": out.name, "audio_url": f"/static/generated_audio/{out.name}",
                "elapsed_sec": round(time.time() - t0, 1), "device": who}
    if not data or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return {"ok": False, "error": f"The {who} sent back something that isn't a WAV file."}
    wav = GENERATED_AUDIO_DIR / f"{stem}.wav.tmp"
    wav.write_bytes(data)
    filename = await asyncio.to_thread(MusicEngine._to_aac, wav, GENERATED_AUDIO_DIR / f"{stem}.m4a")
    if not filename:
        return {"ok": False, "error": f"Couldn't convert the {who}'s song to AAC."}
    return {"ok": True, "filename": filename, "audio_url": f"/static/generated_audio/{filename}",
            "elapsed_sec": round(time.time() - t0, 1), "device": who}
