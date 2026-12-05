"""
The Pixel Network: every device that lends PixelBro its hardware. The brain (this server) holds all the
orchestration; devices are tools it uses, each on its own, whichever are reachable right now.

Two kinds of device, by the software they run:
  worker   legion_worker/ (Windows + NVIDIA, or any PC with the worker): pictures, songs, and chat models
           (the coding, reasoning and standby roles). The first one paired is "the Legion" (settings key "legion",
           where its update and HUD features live); more join as extra workers.
  mac      backend/node_server.py on a Mac: the main chat model and vision, pictures, songs, and video (LTX is
           Apple-only). The first one paired is the primary Mac (settings key "mac_node"; it carries the host link,
           so its own browser is the Host); more join as extra Macs.
Extra devices live in settings key "network_nodes" ({id: config}, same shape as the Legion's / Mac's).

Joining. The Host makes a one-time join token (Settings › Pixel Network › Add a device, or the cluster CLI). The
device's installer carries it, and once the device is up on the tailnet it calls POST /api/v1/network/join with
the token, its tailnet address and its own pairing code. The brain then pairs with it exactly as with the Legion:
it pins the device's certificate only after the device proves it knows that code, and the device locks itself to
the brain's client certificate. A token works once and expires after 24 hours; only its hash is stored.

Routing (see backend/legion.py, backend/cluster.py, backend/runtime_manager.py): each job goes to the best device
that's online and able right now (preferring idle ones). When the primary Mac is unreachable, chat falls back to a
worker's chat model (smaller context), pictures and songs to a worker; video waits for a Mac.
"""

import hashlib
import json
import secrets
import time
from typing import Any, Dict, List, Optional

from .database import get_conn

EXTRA_KEY = "network_nodes"
JOIN_KEY = "network_join_tokens"
JOIN_TTL_SEC = 24 * 3600
KINDS = ("worker", "mac")
_extra_health: Dict[str, Dict[str, Any]] = {}


# ------------------------------------------------------------------ storage
def _read(key: str, default: Any) -> Any:
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return default


def _write(key: str, value: Any) -> None:
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    conn.commit()
    conn.close()


def extras() -> Dict[str, Dict[str, Any]]:
    data = _read(EXTRA_KEY, {})
    return {k: v for k, v in data.items() if isinstance(v, dict) and v.get("kind") in KINDS} if isinstance(data, dict) else {}


def save_extra(node_id: str, cfg: Dict[str, Any]) -> None:
    data = extras()
    data[node_id] = cfg
    _write(EXTRA_KEY, data)
    _extra_health.pop(node_id, None)


def remove_extra(node_id: str) -> bool:
    data = extras()
    if node_id not in data:
        return False
    data.pop(node_id)
    _write(EXTRA_KEY, data)
    _extra_health.pop(node_id, None)
    return True


def _paired(cfg: Dict[str, Any]) -> bool:
    return bool(cfg.get("url") and cfg.get("token") and cfg.get("cert_pem"))


def worker_defaults() -> Dict[str, Any]:
    from . import legion

    return {"kind": "worker", "url": "", "token": "", "cert_pem": "", "name": "", "paired_at": 0,
            "roles": {r: True for r in legion.ROLES}, "models": dict(legion.DEFAULT_MODELS), "allow_private": False}


def _normalize_worker(cfg: Dict[str, Any]) -> Dict[str, Any]:
    from . import legion

    out = {**worker_defaults(), **cfg}
    out["roles"] = {r: bool((cfg.get("roles") or {}).get(r, True)) for r in legion.ROLES}
    models = cfg.get("models") or {}
    out["models"] = {r: (models.get(r) if legion._MODEL_RE.fullmatch(str(models.get(r) or "")) else legion.DEFAULT_MODELS[r])
                     for r in legion.LLM_ROLES}
    return out


# ------------------------------------------------------------------ the devices
def workers() -> List[Dict[str, Any]]:
    """Paired worker devices, the Legion first. Each config carries its "id"."""
    from . import legion

    out = []
    lg = legion.get_config()
    if legion.paired(lg):
        out.append({**lg, "id": "legion", "kind": "worker"})
    for nid, cfg in extras().items():
        if cfg.get("kind") == "worker" and _paired(cfg):
            out.append({**_normalize_worker(cfg), "id": nid})
    return out


def macs() -> List[Dict[str, Any]]:
    """Paired Mac nodes, the primary first."""
    from . import cluster

    out = []
    m = cluster.get_config()
    if cluster.paired(m):
        out.append({**m, "id": "mac", "kind": "mac"})
    for nid, cfg in extras().items():
        if cfg.get("kind") == "mac" and _paired(cfg):
            out.append({**cfg, "id": nid})
    return out


def get(node_id: Optional[str]) -> Optional[Dict[str, Any]]:
    for n in workers() + macs():
        if n["id"] == node_id:
            return n
    return None


def cached_health(node_id: str) -> Optional[Dict[str, Any]]:
    from . import cluster, legion

    if node_id == "legion":
        return legion._health.get("data")
    if node_id == "mac":
        return cluster._health.get("data")
    return (_extra_health.get(node_id) or {}).get("data")


async def health(cfg: Dict[str, Any], refresh: bool = False) -> Optional[Dict[str, Any]]:
    """The device's /v1/health (cached ~10 s while online, ~30 s while not)."""
    from . import cluster, legion

    nid = cfg["id"]
    if nid == "legion":
        return (await legion.status_snapshot(refresh=refresh)).get("health")
    if nid == "mac":
        return (await cluster.status_snapshot(refresh=refresh)).get("health")
    import httpx

    store = _extra_health.setdefault(nid, {"at": 0.0, "data": None, "error": ""})
    ttl = 10.0 if store["data"] else 30.0
    if refresh or time.time() - store["at"] > ttl:
        try:
            async with legion.client(timeout=httpx.Timeout(6.0, connect=2.5), cfg=cfg) as c:
                r = await c.get("/v1/health")
            if r.status_code == 200:
                store.update(at=time.time(), data=r.json(), error="")
                if store["data"].get("client_cert") is False:
                    await legion.register_client(cfg)
            else:
                store.update(at=time.time(), data=None, error=f"HTTP {r.status_code}")
        except httpx.HTTPError as exc:
            store.update(at=time.time(), data=None, error=legion._friendly(exc))
    return store["data"]


def error_for(node_id: str) -> str:
    from . import cluster, legion

    if node_id == "legion":
        return legion._health.get("error") or ""
    if node_id == "mac":
        return cluster._health.get("error") or ""
    return (_extra_health.get(node_id) or {}).get("error") or ""


async def online_macs() -> List[Dict[str, Any]]:
    out = []
    for m in macs():
        if await health(m):
            out.append(m)
    return out


async def snapshot() -> List[Dict[str, Any]]:
    """Every device for the Pixel Network panel and the HUD (no tokens, no certificates)."""
    from . import device_tiers, legion

    out = []
    for n in macs() + workers():
        h = await health(n) or {}
        nid = n["id"]
        lock = legion.node_lock(nid) if n["kind"] == "worker" else None
        out.append({
            "id": nid, "kind": n["kind"], "name": n.get("name") or ("Mac" if n["kind"] == "mac" else "PC"),
            "primary": nid in ("mac", "legion"), "online": bool(h), "error": "" if h else (error_for(nid) or "Checking…"),
            "address": (n.get("url") or "").replace("https://", ""), "paired_at": n.get("paired_at"),
            "roles": n.get("roles") if n["kind"] == "worker" else {"main": True, "vision": True, "diffusion": True, "music": True, "video": True},
            "models": n.get("models") if n["kind"] == "worker" else {},
            "allow_private": bool(n.get("allow_private")) if n["kind"] == "worker" else True,
            "busy": (h.get("busy") or (lock.locked() if lock else False)) or None,
            "paused": bool(h.get("paused")), "version": h.get("version", ""),
            "gpu": h.get("gpu") or {}, "system": h.get("system") or {},
            "can": {
                "chat": bool((h.get("ollama") or {}).get("ready")),
                "image": bool((h.get("image") or {}).get("ready")),
                "music": bool((h.get("music") or {}).get("ready")),
                "video": bool((h.get("video") or {}).get("ready")),
            },
            "chat_models": (h.get("ollama") or {}).get("models") or [],
            **({"hardware_tier": device_tiers.limits_summary(h)} if h else {}),
            "telemetry": h.get("telemetry") or {},
        })
    return out


# ------------------------------------------------------------------ joining
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_join_token(kind: str = "", label: str = "") -> Dict[str, Any]:
    """A one-time token a device's installer uses to join (24 h). Returned once; only its hash is kept."""
    token = "PXN-" + secrets.token_urlsafe(24)
    now = time.time()
    tokens = [t for t in _read(JOIN_KEY, []) if isinstance(t, dict) and t.get("expires", 0) > now and not t.get("used")]
    tokens.append({"hash": _hash(token), "kind": kind if kind in KINDS else "", "label": label[:40], "created": now,
                   "expires": now + JOIN_TTL_SEC, "used": False})
    _write(JOIN_KEY, tokens[-20:])
    return {"token": token, "expires": now + JOIN_TTL_SEC}


def take_join_token(token: str) -> Optional[Dict[str, Any]]:
    """Checks and uses up a join token (constant-time compare of hashes). None if unknown, used or expired."""
    import hmac

    h = _hash(token or "")
    now = time.time()
    tokens = [t for t in _read(JOIN_KEY, []) if isinstance(t, dict)]
    found = None
    for t in tokens:
        if hmac.compare_digest(str(t.get("hash") or ""), h) and not t.get("used") and t.get("expires", 0) > now:
            found = t
    if found:
        found["used"] = True
        found["used_at"] = now
        _write(JOIN_KEY, [t for t in tokens if t.get("expires", 0) > now - 7 * 86400])
    return found


def pending_tokens() -> List[Dict[str, Any]]:
    now = time.time()
    return [{"kind": t.get("kind"), "label": t.get("label"), "expires": t.get("expires")}
            for t in _read(JOIN_KEY, []) if isinstance(t, dict) and not t.get("used") and t.get("expires", 0) > now]


async def join(kind: str, address: str, code: str, name: str = "") -> Dict[str, Any]:
    """Pairs with a device that asked to join (its token already checked). The first worker becomes the Legion and
    the first Mac the primary Mac (with the host link); later ones are extras."""
    from . import cluster, legion

    if kind == "mac":
        if not cluster.paired():
            snap = await cluster.pair(address, code)
            return {"id": "mac", "name": snap.get("name"), "kind": "mac", "primary": True}
        port = cluster.NODE_PORT
    elif kind == "worker":
        if not legion.paired():
            snap = await legion.pair(address, code)
            return {"id": "legion", "name": snap.get("name"), "kind": "worker", "primary": True}
        port = legion.DEFAULT_PORT
    else:
        raise legion.LegionError("Unknown kind of device.")
    url = legion.parse_address(address, port)
    for n in workers() + macs():
        if n.get("url") == url:
            raise legion.LegionError("That device is already part of the network.")
    der, dev_name = await legion.prove_and_pin(url, code)
    import ssl

    nid = "n-" + secrets.token_hex(4)
    cfg = (_normalize_worker({}) if kind == "worker" else {"kind": "mac"})
    cfg.update(kind=kind, url=url, token=legion.normalize_code(code), cert_pem=ssl.DER_cert_to_PEM_cert(der),
               name=(name or dev_name or ("Mac" if kind == "mac" else "PC"))[:40], paired_at=int(time.time()))
    save_extra(nid, cfg)
    full = {**cfg, "id": nid}
    if not await legion.register_client(full, force=True):
        remove_extra(nid)
        raise legion.LegionError("The device refused this server's certificate.")
    h = await health(full, refresh=True)
    if not h:
        remove_extra(nid)
        raise legion.LegionError(f"Paired, but the device refused the code afterwards: {error_for(nid)}")
    if kind == "worker":
        apply_tier(nid, h)
    return {"id": nid, "name": cfg["name"], "kind": kind, "primary": False, "tier": h.get("tier_label", "")}


def apply_tier(node_id: str, h: Dict[str, Any]) -> None:
    """A newly joined worker starts with the jobs its hardware tier allows and that tier's text models (a 4 GB card
    gets 3-4B models, a 16 GB one 14B), instead of the 8 GB defaults. The Host can still change both on its card."""
    from . import device_tiers, legion

    t = device_tiers.tiers().TIERS.get(device_tiers.tier_of(h)) or {}
    caps = device_tiers.caps_of(h) or {}
    cfg = extras().get(node_id)
    if not t or not cfg:
        return
    cfg["roles"] = {r: bool((caps.get(r) or {}).get("ok", True)) for r in legion.ROLES}
    text = t.get("text") or {}
    cfg["models"] = {r: text.get(r) or (cfg.get("models") or {}).get(r) or legion.DEFAULT_MODELS[r] for r in legion.LLM_ROLES}
    save_extra(node_id, cfg)


_hud_task: Dict[str, Any] = {"t": None}


def hud() -> List[Dict[str, Any]]:
    """The extra devices (beyond the primary Mac and the Legion) for the HUD, from cached health (never waits)."""
    import asyncio

    ex = [n for n in workers() + macs() if n["id"] not in ("mac", "legion")]
    task = _hud_task["t"]
    if ex and (task is None or task.done()):
        async def refresh() -> None:
            for n in ex:
                try:
                    await health(n)
                except Exception:
                    pass
        try:
            _hud_task["t"] = asyncio.get_running_loop().create_task(refresh())
        except RuntimeError:
            pass
    out = []
    for n in ex:
        h = cached_health(n["id"]) or {}
        out.append({"id": n["id"], "kind": n["kind"], "name": n.get("name") or "Device", "online": bool(h),
                    "roles": _normalize_worker(n)["roles"] if n["kind"] == "worker" else {},
                    "error": "" if h else (error_for(n["id"]) or "Checking…"), "busy": h.get("busy"),
                    "paused": bool(h.get("paused")), "gpu": h.get("gpu") or {}, "system": h.get("system") or {},
                    "telemetry": {k: (h.get("telemetry") or {}).get(k) for k in ("unified_memory", "cpu_percent", "chip")}})
    return out
