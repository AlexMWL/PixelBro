"""
SQLite Persistence Layer for PixelBro.
Stores model configurations, hardware tuning flags, tasks/to-dos, persistent user memories,
conversation history, model sanity check logs, and paired remote devices & permissions.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DATA_DIR = Path(os.environ.get("PIXELBRO_DATA_DIR") or _PROJECT_ROOT).expanduser()
DB_PATH = _DATA_DIR / "pixelbro_data.db"
GENERATED_DIR = _PROJECT_ROOT / "static" / "generated"
GENERATED_AUDIO_DIR = _PROJECT_ROOT / "static" / "generated_audio"
GENERATED_VIDEO_DIR = _PROJECT_ROOT / "static" / "generated_video"

# Serializes the Security Gate read-modify-write so concurrent brute-force requests can never
# overshoot the failed-attempt counter or race past a cooldown.
_GATE_LOCK = threading.RLock()

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_DEFAULT_AVATAR_COLOR = "#ff1737"
GUEST_PROFILE_ID = "usr-guest"
# Default device-style names: a profile still showing one of these takes the name it asked to be called
_GENERIC_DISPLAY_NAMES = frozenset({
    "primary creator (host)", "iphone operator", "android operator", "remote user", "host operator",
    "new user", "iphone", "android device", "android", "ipad",
})
_GENERIC_HONORIFICS = frozenset({"sir", "chief", "friend", "companion", "user", "iphone", "android device", "android", "remote user", ""})


def sanitize_avatar_color(value: Optional[str], fallback: str = _DEFAULT_AVATAR_COLOR) -> str:
    """Only strict `#rrggbb` colors are persisted (the value is rendered into inline CSS by the UI)."""
    v = (value or "").strip()
    return v if _HEX_COLOR_RE.fullmatch(v) else fallback


def sanitize_traits(traits: Optional[List[Any]], max_items: int = 50, max_len: int = 500) -> List[str]:
    out: List[str] = []
    for t in traits or []:
        s = str(t).strip()[:max_len]
        if s:
            out.append(s)
        if len(out) >= max_items:
            break
    return out

DEFAULT_SETTINGS: Dict[str, Any] = {
    "assistant_name": "PixelBro",
    "user_name": "Sir",
    "system_persona": (
        "You are PixelBro, a sophisticated, "
        "witty, composed, and fiercely capable on-device AI assistant running locally on "
        "an Apple M1 Pro MacBook Pro (32GB Unified Memory). Be concise, helpful, and proactive."
    ),
    "models": {
        "main": {
            "provider": "ollama",
            "model_id": "qwen2.5:7b-instruct",
            "gguf_path": "",
            "ctx_size": 8192,
            "n_gpu_layers": 99,
            "n_cpu_moe": 0,
            "kv_cache_type": "q8_0",
            # Advanced generation options (Models › Advanced)
            "temperature": 0.6,
            "top_p": 0.9,
            "repeat_penalty": 1.1,
            "max_tokens": 0,  # 0 = no limit
            "keep_alive_min": 30,
        },
        "coding": {
            "provider": "ollama",
            "model_id": "qwen2.5-coder:14b",
            "gguf_path": "",
            "ctx_size": 16384,
            "n_gpu_layers": 99,
            "n_cpu_moe": 0,
            "kv_cache_type": "q8_0",
            # Advanced generation options (Models › Advanced)
            "temperature": 0.2,
            "top_p": 0.9,
            "repeat_penalty": 1.1,
            "max_tokens": 0,  # 0 = no limit
            "keep_alive_min": 0,
        },
        "reasoning": {
            "provider": "ollama",
            "model_id": "deepseek-r1:14b",
            "gguf_path": "",
            "ctx_size": 16384,
            "n_gpu_layers": 99,
            "n_cpu_moe": 0,
            "kv_cache_type": "q8_0",
            # Advanced generation options (Models › Advanced)
            "temperature": 0.2,
            "top_p": 0.9,
            "repeat_penalty": 1.1,
            "max_tokens": 0,  # 0 = no limit
            "keep_alive_min": 0,
        },
        "diffusion": {
            "provider": "diffusion_mps",
            "model_id": "stabilityai/sdxl-turbo",
            "steps": 4,
            "guidance_scale": 0.0,
            "width": 512,
            "height": 512,
            "seed": -1,  # -1 = random
            "negative_prompt": "blurry, low quality, distorted, watermark, deformed, text, letters",
        },
        # Smaller chat model that answers other devices while a heavy task (song, image, 14B specialist)
        # has the main model unloaded; must fit in the memory that task leaves free.
        "standby": {
            "provider": "ollama",
            "model_id": "qwen2.5:7b-instruct",
            "gguf_path": "",
            "ctx_size": 4096,
            "n_gpu_layers": 99,
            "n_cpu_moe": 0,
            "kv_cache_type": "q8_0",
            # Advanced generation options (Models › Advanced)
            "temperature": 0.6,
            "top_p": 0.9,
            "repeat_penalty": 1.1,
            "max_tokens": 0,  # 0 = no limit
            "keep_alive_min": 3,
        },
        # Reads pictures (attached photos, gallery descriptions, photo-edit plans, the studio's art director) when the
        # main chat model can't see (runtime_manager.vision_slot); let go soon after so the main model gets its memory back
        "vision": {
            "provider": "ollama",
            "model_id": "gemma3:12b",
            "gguf_path": "",
            "ctx_size": 16384,
            "n_gpu_layers": 99,
            "n_cpu_moe": 0,
            "kv_cache_type": "q8_0",
            "temperature": 0.65,
            "top_p": 0.9,
            "repeat_penalty": 1.1,
            "max_tokens": 0,
            "keep_alive_min": 2,
        },
        # Songs with sung lyrics via a local ACE-Step 1.5 server (vendor/ACE-Step-1.5)
        "music": {
            "provider": "ace_step",
            "model_id": "acestep-v15-turbo",
            "duration_sec": 90,
            "inference_steps": 8,
            "guidance_scale": 7.0,
            "seed": -1,
            "bpm": 0,  # 0 = let ACE-Step decide
            "key_scale": "",
            "time_signature": "",
            "vocal_language": "en",
            "thinking": True,  # 5Hz LM plans melody/structure first
            "infer_method": "ode",
        },
        "video": {
            "provider": "ltx_mlx",
            "model_id": "ltx-2.3-mlx-q4",
            "duration_sec": 4,
            "resolution": "704x448",
            # Movies render many shots, so they keep a lighter size (a 704x448 movie takes about twice as long)
            "movie_resolution": "512x320",
            "frame_rate": 24,
            "seed": -1,
            "audio": True,
            "low_ram": False,  # stream weights from disk: slower, leaves more memory free
        },
    },
    "memory_management": {
        "unload_main_on_handoff": True,
        "reload_main_after_handoff": True,
        "main_keep_alive": "30m",
        "ollama_host": "http://127.0.0.1:11434",
        "llama_server_bin": "llama-server",
        "llama_server_port": 8089,
    },
    "ios_server": {
        "host": "0.0.0.0",
        "port": 6969,
        "code_rotation_seconds": 60,
    },
}


def get_conn() -> sqlite3.Connection:
    if _DATA_DIR != _PROJECT_ROOT:
        _DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 15000;")
    # WAL + NORMAL: commits skip the fsync of every write and stay crash-safe for the app (standard for WAL)
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


def _lock_down_db_files() -> None:
    """The database holds device-token hashes, private chats and the gate secret: owner-only perms."""
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(DB_PATH) + suffix)
        if p.exists():
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def init_db() -> None:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            category TEXT DEFAULT 'General',
            priority TEXT DEFAULT 'normal',
            due_date TEXT DEFAULT '',
            completed INTEGER DEFAULT 0,
            created_at REAL NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            tag TEXT DEFAULT 'preference',
            created_at REAL NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_threads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            icon TEXT DEFAULT '💬',
            owner_profile_id TEXT NOT NULL DEFAULT 'usr-host',
            is_locked INTEGER DEFAULT 0,
            is_ephemeral INTEGER DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    try:
        cur.execute("ALTER TABLE chat_threads ADD COLUMN icon TEXT DEFAULT '💬'")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE chat_threads ADD COLUMN is_ephemeral INTEGER DEFAULT 0")
    except Exception:
        pass
    # Soft-delete archive: chats deleted from remote devices are hidden here until the Host restores or purges them.
    for col_sql in (
        "ALTER TABLE chat_threads ADD COLUMN is_archived INTEGER DEFAULT 0",
        "ALTER TABLE chat_threads ADD COLUMN archived_at REAL DEFAULT 0",
        "ALTER TABLE chat_threads ADD COLUMN archived_by TEXT DEFAULT ''",
    ):
        try:
            cur.execute(col_sql)
        except Exception:
            pass
    cur.execute("UPDATE chat_threads SET icon = '💬' WHERE icon IS NULL OR icon = ''")
    # Clean up any leftover ephemeral threads on startup so they never survive restart
    cur.execute("DELETE FROM chat_threads WHERE is_ephemeral = 1")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT DEFAULT 'chat-main',
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            metadata TEXT DEFAULT '{}',
            created_at REAL NOT NULL
        )
        """
    )
    try:
        cur.execute("ALTER TABLE messages ADD COLUMN chat_id TEXT DEFAULT 'chat-main'")
    except Exception:
        pass
    cur.execute("UPDATE messages SET chat_id = 'chat-main' WHERE chat_id IS NULL OR chat_id = ''")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sanity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slot TEXT NOT NULL,
            model_id TEXT NOT NULL,
            status TEXT NOT NULL,
            raw_error TEXT DEFAULT '',
            ai_explanation TEXT DEFAULT '',
            created_at REAL NOT NULL
        )
        """
    )
    try:  # which device the check ran on (added with per-device checks; older rows have none)
        cur.execute("ALTER TABLE sanity_logs ADD COLUMN device TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS remote_devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT UNIQUE NOT NULL,
            device_name TEXT NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            user_agent TEXT DEFAULT '',
            last_ip TEXT DEFAULT '',
            allow_admin INTEGER DEFAULT 0,
            allow_show_code INTEGER DEFAULT 0,
            profile_id TEXT DEFAULT '',
            revoked INTEGER DEFAULT 0,
            first_paired_at REAL NOT NULL,
            last_seen_at REAL NOT NULL
        )
        """
    )
    # Migrate existing remote_devices table if allow_show_code or profile_id columns were not present yet
    try:
        cur.execute("ALTER TABLE remote_devices ADD COLUMN allow_show_code INTEGER DEFAULT 0")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE remote_devices ADD COLUMN profile_id TEXT DEFAULT ''")
    except Exception:
        pass
    # Rotating device tokens with copy detection (see authenticate_device_token)
    for col_sql in (
        "ALTER TABLE remote_devices ADD COLUMN prev_token_hash TEXT DEFAULT ''",
        # Who created a task / memory (profile id): only they or the Host may delete it
        "ALTER TABLE tasks ADD COLUMN created_by TEXT DEFAULT ''",
        # OP mode: the Host may let one device act as a second host (allow_op); the device switches it on/off
        "ALTER TABLE remote_devices ADD COLUMN allow_op INTEGER DEFAULT 0",
        "ALTER TABLE remote_devices ADD COLUMN op_mode INTEGER DEFAULT 0",
        # What other household members may read about a person: built from shared (unlocked) chats only,
        # while the full dossier (bio_summary etc.) also learns from that person's locked chats.
        "ALTER TABLE user_profiles ADD COLUMN public_summary TEXT DEFAULT ''",
        "ALTER TABLE memories ADD COLUMN created_by TEXT DEFAULT ''",
        "ALTER TABLE remote_devices ADD COLUMN token_rotated_at REAL DEFAULT 0",
        "ALTER TABLE remote_devices ADD COLUMN current_token_used INTEGER DEFAULT 1",
        "ALTER TABLE remote_devices ADD COLUMN ua_family TEXT DEFAULT ''",
        # Device-bound key (WebCrypto ECDSA P-256 public key, base64 SPKI). Once set, the session cookie
        # is short-lived and can only be renewed with a signature from the device's unexportable key.
        "ALTER TABLE remote_devices ADD COLUMN device_pubkey TEXT DEFAULT ''",
        "ALTER TABLE remote_devices ADD COLUMN key_bound_at REAL DEFAULT 0",
        # Reminders (backend/scheduler.py): when to remind (epoch, household time), how it repeats, who and where
        "ALTER TABLE tasks ADD COLUMN remind_at REAL DEFAULT 0",
        "ALTER TABLE tasks ADD COLUMN repeat_rule TEXT DEFAULT ''",
        "ALTER TABLE tasks ADD COLUMN reminded_at REAL DEFAULT 0",
        "ALTER TABLE tasks ADD COLUMN remind_profile TEXT DEFAULT ''",
        "ALTER TABLE tasks ADD COLUMN remind_chat TEXT DEFAULT ''",
        # Running summary of a long chat's older messages (orchestrator._refresh_chat_summary): the prompt shows only
        # the newest 6-13 messages, so this is how PixelBro remembers what was said before that
        "ALTER TABLE chat_threads ADD COLUMN summary TEXT DEFAULT ''",
        "ALTER TABLE chat_threads ADD COLUMN summary_upto INTEGER DEFAULT 0",
        # What a person asked for in how PixelBro talks to them ("keep it short", "talk like a pirate"): set only by
        # their own requests (or the dossier editor), never by the background profile refresh
        "ALTER TABLE user_profiles ADD COLUMN style_requests TEXT DEFAULT '[]'",
        # Who may see a task: 'household' (the shared list) or 'personal' (only its creator and the Host). Tasks
        # PixelBro adds from someone's locked chat are personal, so a private to-do never shows up on others' devices.
        "ALTER TABLE tasks ADD COLUMN visibility TEXT DEFAULT 'household'",
    ):
        try:
            cur.execute(col_sql)
        except Exception:
            pass

    # What PixelBro knows about each person (backend/facts.py): short facts, private to that person.
    # scope 'shared' = learned in a shared chat (may come up in any chat with them); 'private' = learned in their own
    # locked chat or written by hand (only used in their locked chats). pinned = asked for or written by hand: the
    # server's dossier keeper never retires or rewrites it.
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS profile_facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'other',
            fact TEXT NOT NULL,
            norm TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'chat',
            scope TEXT NOT NULL DEFAULT 'shared',
            pinned INTEGER NOT NULL DEFAULT 0,
            mentions INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            last_seen_at REAL NOT NULL,
            last_used_at REAL NOT NULL DEFAULT 0
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_profile_facts_pid ON profile_facts(profile_id)")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS user_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id TEXT UNIQUE NOT NULL,
            display_name TEXT NOT NULL,
            honorific TEXT DEFAULT 'Sir',
            role_relation TEXT DEFAULT 'Companion',
            humor_and_tone TEXT DEFAULT 'Dry British wit, conversational & observant',
            response_directive TEXT DEFAULT '',
            bio_summary TEXT DEFAULT '',
            learned_traits TEXT DEFAULT '[]',
            interaction_count INTEGER DEFAULT 0,
            avatar_color TEXT DEFAULT '#ff1737',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS security_gate_state (
            scope_key TEXT PRIMARY KEY,
            failed_attempts INTEGER DEFAULT 0,
            cooldown_tier INTEGER DEFAULT 0,
            current_cooldown_sec INTEGER DEFAULT 0,
            locked_until REAL DEFAULT 0,
            last_failed_at REAL DEFAULT 0,
            last_ip TEXT DEFAULT '',
            last_ua TEXT DEFAULT ''
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS security_audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            client_ip TEXT DEFAULT '',
            user_agent TEXT DEFAULT '',
            detail TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )

    # Gallery index for synthesized images. `chat_id` ties each image to its chat so the gallery can
    # apply the same lock rules as the chat itself; `is_ephemeral` rows are never listed.
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS images (
            image_id TEXT PRIMARY KEY,
            chat_id TEXT DEFAULT '',
            profile_id TEXT DEFAULT '',
            prompt TEXT DEFAULT '',
            model_id TEXT DEFAULT '',
            is_ephemeral INTEGER DEFAULT 0,
            description TEXT DEFAULT '',
            tags TEXT DEFAULT '[]',
            vision_model TEXT DEFAULT '',
            analyzed_at REAL DEFAULT 0,
            created_at REAL NOT NULL
        )
        """
    )

    # Thumbs up/down on assistant replies. Prompt/response text is snapshotted so feedback survives
    # chat deletion and can be exported as training data. One rating per (message, profile).
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS message_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL,
            chat_id TEXT DEFAULT '',
            profile_id TEXT NOT NULL,
            rating INTEGER NOT NULL,
            comment TEXT DEFAULT '',
            prompt_text TEXT DEFAULT '',
            response_text TEXT DEFAULT '',
            model_id TEXT DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(message_id, profile_id)
        )
        """
    )

    # Generated songs; visibility follows the chat they were made in (like the image gallery)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS videos (
            video_id TEXT PRIMARY KEY,
            chat_id TEXT DEFAULT '',
            profile_id TEXT DEFAULT '',
            title TEXT DEFAULT '',
            prompt TEXT DEFAULT '',
            duration_sec REAL DEFAULT 0,
            model_id TEXT DEFAULT '',
            is_ephemeral INTEGER DEFAULT 0,
            created_at REAL NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS tracks (
            track_id TEXT PRIMARY KEY,
            chat_id TEXT DEFAULT '',
            profile_id TEXT DEFAULT '',
            title TEXT DEFAULT '',
            caption TEXT DEFAULT '',
            lyrics TEXT DEFAULT '',
            duration_sec REAL DEFAULT 0,
            model_id TEXT DEFAULT '',
            is_ephemeral INTEGER DEFAULT 0,
            created_at REAL NOT NULL
        )
        """
    )

    # One-time guest pairing codes (non-expiring), stored only as salted scrypt hashes. The Host sees each
    # code once, when the set is generated. A used code stays listed (crossed out) until the set is regenerated.
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS guest_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label INTEGER NOT NULL DEFAULT 0,
            code_salt BLOB NOT NULL,
            code_hash BLOB NOT NULL,
            created_at REAL NOT NULL,
            used_at REAL DEFAULT 0,
            used_by TEXT DEFAULT '',
            used_device_id TEXT DEFAULT ''
        )
        """
    )
    conn.commit()
    _migrate_plaintext_guest_codes(conn)

    cur.execute("SELECT COUNT(*) as cnt FROM security_gate_state WHERE scope_key = 'global_gate'")
    if cur.fetchone()["cnt"] == 0:
        cur.execute(
            """
            INSERT INTO security_gate_state (
                scope_key, failed_attempts, cooldown_tier, current_cooldown_sec, locked_until, last_failed_at, last_ip, last_ua
            ) VALUES ('global_gate', 0, 0, 0, 0, 0, '', '')
            """
        )

    cur.execute("SELECT value FROM settings WHERE key = 'gate_seal_secret'")
    if not cur.fetchone():
        cur.execute(
            "INSERT INTO settings (key, value) VALUES ('gate_seal_secret', ?)",
            (secrets.token_hex(32),),
        )

    # Seed default settings if missing, or upgrade placeholder diffusion synth to real SDXL-Turbo MPS
    cur.execute("SELECT value FROM settings WHERE key = 'config'")
    existing_cfg_row = cur.fetchone()
    if not existing_cfg_row:
        cur.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            ("config", json.dumps(DEFAULT_SETTINGS)),
        )
    else:
        try:
            cfg_data = json.loads(existing_cfg_row["value"])
            diff_cfg = cfg_data.get("models", {}).get("diffusion", {})
            if diff_cfg.get("model_id") == "pixelbro-blueprint-synth":
                cfg_data["models"]["diffusion"] = DEFAULT_SETTINGS["models"]["diffusion"].copy()
                cur.execute(
                    "UPDATE settings SET value = ? WHERE key = 'config'",
                    (json.dumps(cfg_data),),
                )
        except Exception:
            pass

    # Seed starter tasks & memories once, on a brand-new database. A flag remembers that it happened, so deleting
    # them all later doesn't bring them back on the next start (they used to reappear whenever a list was empty).
    cur.execute("SELECT value FROM settings WHERE key = 'starters_seeded'")
    seed_starters = cur.fetchone() is None
    if seed_starters:
        cur.execute("INSERT INTO settings (key, value) VALUES ('starters_seeded', '1')")
        cur.execute("SELECT COUNT(*) as cnt FROM tasks")
        seed_tasks = cur.fetchone()["cnt"] == 0
        cur.execute("SELECT COUNT(*) as cnt FROM memories")
        seed_memories = cur.fetchone()["cnt"] == 0
        cur.execute("SELECT COUNT(*) as cnt FROM user_profiles")
        if cur.fetchone()["cnt"] > 0:  # an existing install (before this flag): never re-seed it
            seed_tasks = seed_memories = False
    else:
        seed_tasks = seed_memories = False
    if seed_tasks:
        now = time.time()
        starter_tasks = [
            ("Run PixelBro Model Sanity Check & select primary M1 Pro models", "System", "high", "Today", 0, now),
            ("Test Coding Specialist handoff (unload Main -> run Coder -> reload Main)", "AI Workflow", "high", "Today", 0, now),
            ("Test Diffusion Specialist image prompt translation & synthesis", "Creative", "normal", "Today", 0, now),
            ("Pair remote phone/tablet using the 6-digit Host Verification Code", "Mobile", "normal", "This Week", 0, now),
        ]
        cur.executemany(
            "INSERT INTO tasks (title, category, priority, due_date, completed, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            starter_tasks,
        )

    if seed_memories:
        now = time.time()
        starter_memories = [
            ("Primary Hardware: 2021 MacBook Pro with Apple M1 Pro and 32GB Unified Memory (200 GB/s bandwidth).", "hardware", now),
            ("Architecture Rule: Unload Main Model from Unified Memory before running heavy Coding or Diffusion specialists, then reload Main Model after completion.", "system", now),
            ("Optimization Rule: Use MoE models (like Qwen3-30B-A3B) and 8-bit KV cache quantization (q8_0) for high-speed local inference.", "optimization", now),
        ]
        cur.executemany(
            "INSERT INTO memories (content, tag, created_at) VALUES (?, ?, ?)",
            starter_memories,
        )

    # Seed & backfill User Profiles for Host and any paired remote devices
    now = time.time()
    cur.execute("SELECT COUNT(*) as cnt FROM user_profiles WHERE profile_id = 'usr-host'")
    if cur.fetchone()["cnt"] == 0:
        cur.execute(
            """
            INSERT INTO user_profiles (
                profile_id, display_name, honorific, role_relation, humor_and_tone,
                response_directive, bio_summary, learned_traits, interaction_count, avatar_color, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "usr-host",
                "Primary Creator (Host)",
                "Sir",
                "System Architect & Host Owner",
                "Executive, sharp dry British wit, playful banter when joking",
                "Treat as the primary architect of PixelBro. Address as 'Sir'. Balance crisp technical precision on system/coding queries with dry, deadpan PixelBro humor when joking (e.g., pretending to be a potato in mud).",
                "Primary creator and operator of the PixelBro M1 Pro 32GB Brain Server. Appreciates multi-model hardware orchestration, visual creative interpretations, and deadpan Iron Man-style banter without stiff lectures.",
                json.dumps([
                    "Owns 2021 MacBook Pro M1 Pro (32GB Unified Memory)",
                    "Built PixelBro multi-model orchestrator & remote mobile network",
                    "Enjoys dry deadpan humor ('sit in mud and pretend I'm a potato')",
                    "Interested in Zen koans ('sound of one hand clapping') & visual synthesis"
                ]),
                11,
                "#ff1737",
                now,
                now,
            ),
        )

    # Ensure every paired remote device has a linked User Profile (and seed rich initial profiles from their history)
    existing_devs = cur.execute("SELECT id, device_id, device_name, profile_id FROM remote_devices WHERE revoked = 0").fetchall()
    for dev in existing_devs:
        dev_id = dev["device_id"]
        dev_name = dev["device_name"] or ""
        prof_id = (dev["profile_id"] or "").strip()
        if not prof_id:
            if "iphone" in dev_name.lower():
                prof_id = "usr-iphone"
                cur.execute("SELECT COUNT(*) as cnt FROM user_profiles WHERE profile_id = ?", (prof_id,))
                if cur.fetchone()["cnt"] == 0:
                    cur.execute(
                        """
                        INSERT INTO user_profiles (
                            profile_id, display_name, honorific, role_relation, humor_and_tone,
                            response_directive, bio_summary, learned_traits, interaction_count, avatar_color, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            prof_id,
                            "iPhone Operator",
                            "Sir",
                            "Primary Mobile Companion & Banter Specialist",
                            "Heavy sarcasm, chaotic deadpan absurdist humor, witty & self-aware ('reputation for doing unhinged things')",
                            "Play along with their sarcasm, dark/absurdist jokes, and running gags (like the 'bathing toaster' and 'gremlins') using clever, dry British PixelBro wit! NEVER give stiff, parental, or preachy safety lectures—banter back like Tony Stark's PixelBro.",
                            "Connects via iPhone. Highly conversational, testing PixelBro's grasp of sarcasm, irony, and chaotic humor. Frequently riffs on running gags (missing bathing toaster stolen by gremlins, screaming at midnight to keep property values low) alongside genuine visual & philosophical requests.",
                            json.dumps([
                                "Uses heavy sarcasm, irony, and deadpan absurdist humor",
                                "Running gag: Searching for a 'bathing toaster' stolen by gremlins",
                                "Dislikes stiff 'dad-like' lectures; explicitly values humor & sarcasm recognition",
                                "Curious about Zen koans, deep-sea nematodes, and atmospheric scarecrow art"
                            ]),
                            28,
                            "#ff9f1c",
                            now,
                            now,
                        ),
                    )
            elif "android" in dev_name.lower():
                prof_id = "usr-android"
                cur.execute("SELECT COUNT(*) as cnt FROM user_profiles WHERE profile_id = ?", (prof_id,))
                if cur.fetchone()["cnt"] == 0:
                    cur.execute(
                        """
                        INSERT INTO user_profiles (
                            profile_id, display_name, honorific, role_relation, humor_and_tone,
                            response_directive, bio_summary, learned_traits, interaction_count, avatar_color, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            prof_id,
                            "Android Operator",
                            "Chief",
                            "Remote Guest & Sci-Fi / Visual Explorer",
                            "Imaginative, cyberpunk/anime & gothic tropes, edgy sci-fi hypotheticals",
                            "Address as 'Chief' (or their chosen name). Respond to sci-fi, cyberpunk, and dark-fantasy prompts (like cybernetic/crimson eye replacements, power suits, or dragon broods) as cool creative/fictional worldbuilding or dry banter rather than literal medical warnings.",
                            "Connects via Android Device. Primarily uses PixelBro for creative visual generation, retro automotive design (1986 Lamborghini Design 90), Iron Man-style power suit schematics, lunar pareidolia questions, and dark cyberpunk/anime tropes (crimson/blue eye replacements).",
                            json.dumps([
                                "Enjoys fantasy & gothic visual generation (dragon broods, haunted mansions)",
                                "Fan of retro supercars (1986 Lamborghini Design 90)",
                                "Jokes about sci-fi/anime tropes (crimson/blue iris eye replacements & power suit schematics)",
                                "Asks analytical/curiosity questions ('Why does the moon look like an eye?')"
                            ]),
                            8,
                            "#00e5a3",
                            now,
                            now,
                        ),
                    )
            else:
                prof_id = f"usr-{dev_id[-6:]}"
                cur.execute("SELECT COUNT(*) as cnt FROM user_profiles WHERE profile_id = ?", (prof_id,))
                if cur.fetchone()["cnt"] == 0:
                    cur.execute(
                        """
                        INSERT INTO user_profiles (
                            profile_id, display_name, honorific, role_relation, humor_and_tone,
                            response_directive, bio_summary, learned_traits, interaction_count, avatar_color, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            prof_id,
                            dev_name.split("(")[0].strip() or "Remote User",
                            "Friend",
                            "Remote Companion",
                            "Observing communication style...",
                            "Be witty, helpful, and attentive while learning this user's preferences and sense of humor.",
                            f"Paired via {dev_name}. PixelBro is actively building a behavioral and preference profile from interactions.",
                            json.dumps([f"Connects via {dev_name}"]),
                            1,
                            "#3b82f6",
                            now,
                            now,
                        ),
                    )
            cur.execute("UPDATE remote_devices SET profile_id = ? WHERE id = ?", (prof_id, dev["id"]))

    # Sync any user profiles where the user set a preferred name in `honorific` (e.g. a custom nickname)
    # while `display_name` was still a default generic device label ("Primary Creator (Host)", "iPhone Operator", "Android Operator").
    all_prof_rows = cur.execute("SELECT profile_id, display_name, honorific FROM user_profiles").fetchall()
    for prow in all_prof_rows:
        dname = (prow["display_name"] or "").strip()
        hon = (prow["honorific"] or "").strip()
        if dname.lower() in _GENERIC_DISPLAY_NAMES and hon.lower() not in _GENERIC_HONORIFICS:
            cur.execute(
                "UPDATE user_profiles SET display_name = ? WHERE profile_id = ?",
                (hon, prow["profile_id"]),
            )

    # Ensure the default 'chat-main' thread exists and can never be locked to any profile
    cur.execute("SELECT COUNT(*) as cnt FROM chat_threads WHERE chat_id = 'chat-main'")
    if cur.fetchone()["cnt"] == 0:
        cur.execute(
            """
            INSERT INTO chat_threads (chat_id, title, owner_profile_id, is_locked, created_at, updated_at)
            VALUES ('chat-main', 'Main Neural Channel', 'usr-host', 0, ?, ?)
            """,
            (now, now),
        )
    else:
        cur.execute(
            "UPDATE chat_threads SET is_locked = 0, owner_profile_id = 'usr-host' WHERE chat_id = 'chat-main'"
        )

    # Indexes for the queries that run on every message and page load
    for ddl in (
        "CREATE INDEX IF NOT EXISTS idx_messages_chat_id ON messages (chat_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_audit_event_type ON security_audit_logs (event_type, id)",
        "CREATE INDEX IF NOT EXISTS idx_images_chat_id ON images (chat_id)",
        "CREATE INDEX IF NOT EXISTS idx_tracks_chat_id ON tracks (chat_id)",
        "CREATE INDEX IF NOT EXISTS idx_videos_chat_id ON videos (chat_id)",
    ):
        cur.execute(ddl)

    conn.commit()
    conn.close()

    # Remote devices whose profile no longer exists must never inherit the Host profile (which owns
    # the Host's locked chats): park them on the unprivileged Guest profile instead.
    _ensure_guest_profile()
    conn = get_conn()
    conn.execute(
        """
        UPDATE remote_devices SET profile_id = ?
        WHERE revoked = 0
          AND (profile_id IS NULL OR profile_id = '' OR profile_id NOT IN (SELECT profile_id FROM user_profiles))
        """,
        (GUEST_PROFILE_ID,),
    )
    conn.commit()
    conn.execute("PRAGMA optimize")
    conn.close()
    _lock_down_db_files()


def _ensure_guest_profile() -> None:
    conn = get_conn()
    exists = conn.execute(
        "SELECT 1 FROM user_profiles WHERE profile_id = ?", (GUEST_PROFILE_ID,)
    ).fetchone()
    conn.close()
    if not exists:
        create_user_profile(
            display_name="Guest",
            honorific="Guest",
            role_relation="Unassigned Remote User",
            bio_summary="Fallback profile for paired devices with no profile assigned.",
            avatar_color="#6b7280",
            profile_id=GUEST_PROFILE_ID,
        )


def get_settings() -> Dict[str, Any]:
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    if not DB_PATH.exists():
        return merged
    conn = get_conn()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = 'config'").fetchone()
    except sqlite3.OperationalError:
        row = None
    finally:
        conn.close()
    if not row:
        return merged
    try:
        saved = json.loads(row["value"])
    except (TypeError, ValueError):
        return merged
    for k, v in saved.items():
        if isinstance(v, dict) and k in merged and isinstance(merged[k], dict):
            merged[k].update(v)
        else:
            merged[k] = v
    # Re-validate on read as well so a stale/tampered stored config can never reach subprocess argv
    return _sanitize_settings(merged)


_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,119}$")
_KEEP_ALIVE_RE = re.compile(r"^(-1|\d{1,4}[smh])$")
_TEXT_PROVIDERS = {"ollama", "llama_cpp"}
_DIFFUSION_PROVIDERS = {"diffusion_mps", "builtin_synth"}
_MUSIC_MODELS = {"acestep-v15-turbo", "acestep-v15-sft", "acestep-v15-base", "acestep-v15-xl-sft", "acestep-v15-xl-base",
                 "acestep-v15-xl-turbo"}
_VIDEO_MODELS = {"ltx-2.3-mlx-q4"}
_VOCAL_LANGUAGES = {"en", "es", "fr", "de", "it", "pt", "ja", "ko", "zh", "ru", "nl", "unknown"}
# Width x height; both multiples of 64 as the two-stage LTX pipeline requires. Landscape, portrait, square.
_VIDEO_RESOLUTIONS = {"704x448", "512x320", "448x704", "512x512", "960x544"}
_KV_CACHE_TYPES = {"", "f16", "q8_0", "q4_0"}
_ALLOWED_TOP_LEVEL = {"assistant_name", "user_name", "system_persona", "models", "memory_management", "ios_server"}


def is_valid_model_id(model_id: str) -> bool:
    return bool(_MODEL_ID_RE.fullmatch((model_id or "").strip()))


def _clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _clamp_float(value: Any, lo: float, hi: float, default: float) -> float:
    try:
        return max(lo, min(hi, float(value)))
    except (TypeError, ValueError):
        return default


def _sanitize_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """
    Settings can be edited by remote devices granted Admin permission, and several values reach
    subprocess argv / HTTP clients / inline HTML. Everything is therefore re-validated against a
    strict allow-list on every save; invalid values fall back to the safe defaults.
    """
    defaults = json.loads(json.dumps(DEFAULT_SETTINGS))
    out: Dict[str, Any] = {k: v for k, v in cfg.items() if k in _ALLOWED_TOP_LEVEL}

    for key, limit in (("assistant_name", 60), ("user_name", 60), ("system_persona", 4000)):
        val = out.get(key, defaults[key])
        out[key] = (str(val).strip()[:limit] or defaults[key]) if isinstance(val, (str, int, float)) else defaults[key]

    models_in = out.get("models") if isinstance(out.get("models"), dict) else {}
    models_out: Dict[str, Any] = {}
    for slot, slot_def in defaults["models"].items():
        slot_cfg = dict(slot_def)
        incoming = models_in.get(slot)
        if isinstance(incoming, dict):
            slot_cfg.update({k: v for k, v in incoming.items() if k in slot_def})
        if slot == "video":
            slot_cfg["provider"] = "ltx_mlx"
            if slot_cfg.get("model_id") not in _VIDEO_MODELS:
                slot_cfg["model_id"] = slot_def["model_id"]
            slot_cfg["duration_sec"] = _clamp_int(slot_cfg.get("duration_sec"), 2, 20, slot_def["duration_sec"])
            slot_cfg["speed"] = slot_cfg.get("speed") if slot_cfg.get("speed") in ("quick", "detailed") else "detailed"
            slot_cfg["frame_rate"] = 30 if slot_cfg.get("frame_rate") == 30 else 24
            slot_cfg["seed"] = _clamp_int(slot_cfg.get("seed"), -1, 2**31 - 1, -1)
            slot_cfg["audio"] = bool(slot_cfg.get("audio", True))
            slot_cfg["low_ram"] = bool(slot_cfg.get("low_ram", False))
            if slot_cfg.get("resolution") not in _VIDEO_RESOLUTIONS:
                slot_cfg["resolution"] = slot_def["resolution"]
            if slot_cfg.get("movie_resolution") not in _VIDEO_RESOLUTIONS:
                slot_cfg["movie_resolution"] = slot_def["movie_resolution"]
            models_out[slot] = slot_cfg
            continue
        if slot == "music":
            slot_cfg["provider"] = "ace_step"
            if slot_cfg.get("model_id") not in _MUSIC_MODELS:
                slot_cfg["model_id"] = slot_def["model_id"]
            slot_cfg["duration_sec"] = _clamp_int(slot_cfg.get("duration_sec"), 15, 300, slot_def["duration_sec"])
            slot_cfg["speed"] = slot_cfg.get("speed") if slot_cfg.get("speed") in ("quick", "detailed") else "detailed"
            slot_cfg["inference_steps"] = _clamp_int(slot_cfg.get("inference_steps"), 1, 100, 8)
            slot_cfg["guidance_scale"] = _clamp_float(slot_cfg.get("guidance_scale"), 1.0, 15.0, 7.0)
            slot_cfg["seed"] = _clamp_int(slot_cfg.get("seed"), -1, 2**31 - 1, -1)
            bpm = _clamp_int(slot_cfg.get("bpm"), 0, 240, 0)
            slot_cfg["bpm"] = 0 if bpm < 40 else bpm
            ks = str(slot_cfg.get("key_scale") or "").strip()
            slot_cfg["key_scale"] = ks if re.fullmatch(r"(?:[A-G](?:#|b)?\s+(?:major|minor))?", ks) else ""
            slot_cfg["time_signature"] = slot_cfg.get("time_signature") if slot_cfg.get("time_signature") in ("", "2", "3", "4", "6") else ""
            slot_cfg["vocal_language"] = slot_cfg.get("vocal_language") if slot_cfg.get("vocal_language") in _VOCAL_LANGUAGES else "en"
            slot_cfg["thinking"] = bool(slot_cfg.get("thinking", True))
            slot_cfg["infer_method"] = slot_cfg.get("infer_method") if slot_cfg.get("infer_method") in ("ode", "sde") else "ode"
            models_out[slot] = slot_cfg
            continue
        is_diff = slot == "diffusion"
        allowed = _DIFFUSION_PROVIDERS if is_diff else _TEXT_PROVIDERS
        if slot_cfg.get("provider") not in allowed:
            slot_cfg["provider"] = slot_def["provider"]
        mid = str(slot_cfg.get("model_id") or "").strip()
        slot_cfg["model_id"] = mid if _MODEL_ID_RE.fullmatch(mid) else slot_def["model_id"]
        if is_diff:
            slot_cfg["steps"] = _clamp_int(slot_cfg.get("steps"), 1, 100, slot_def["steps"])
            slot_cfg["guidance_scale"] = _clamp_float(slot_cfg.get("guidance_scale"), 0.0, 20.0, 0.0)
            slot_cfg["width"] = _clamp_int(slot_cfg.get("width"), 64, 1536, slot_def["width"])
            slot_cfg["height"] = _clamp_int(slot_cfg.get("height"), 64, 1536, slot_def["height"])
            slot_cfg["width"] -= slot_cfg["width"] % 8  # diffusion needs multiples of 8
            slot_cfg["height"] -= slot_cfg["height"] % 8
            slot_cfg["seed"] = _clamp_int(slot_cfg.get("seed"), -1, 2**31 - 1, -1)
            slot_cfg["negative_prompt"] = str(slot_cfg.get("negative_prompt") or "").replace("\x00", "").strip()[:500]
        else:
            slot_cfg["ctx_size"] = _clamp_int(slot_cfg.get("ctx_size"), 512, 131072, slot_def["ctx_size"])
            slot_cfg["n_gpu_layers"] = _clamp_int(slot_cfg.get("n_gpu_layers"), 0, 999, slot_def["n_gpu_layers"])
            slot_cfg["n_cpu_moe"] = _clamp_int(slot_cfg.get("n_cpu_moe"), 0, 999, 0)
            if slot_cfg.get("kv_cache_type") not in _KV_CACHE_TYPES:
                slot_cfg["kv_cache_type"] = "q8_0"
            gp = str(slot_cfg.get("gguf_path") or "").strip()
            if gp and (".." in gp or "\x00" in gp or not gp.lower().endswith(".gguf")):
                gp = ""
            slot_cfg["gguf_path"] = gp
            slot_cfg["temperature"] = _clamp_float(slot_cfg.get("temperature"), 0.0, 2.0, slot_def["temperature"])
            slot_cfg["top_p"] = _clamp_float(slot_cfg.get("top_p"), 0.05, 1.0, 0.9)
            slot_cfg["repeat_penalty"] = _clamp_float(slot_cfg.get("repeat_penalty"), 1.0, 2.0, 1.1)
            mt = _clamp_int(slot_cfg.get("max_tokens"), 0, 32768, 0)
            slot_cfg["max_tokens"] = 0 if mt == 0 else max(64, mt)
            slot_cfg["keep_alive_min"] = _clamp_int(slot_cfg.get("keep_alive_min"), 0, 240, slot_def["keep_alive_min"])
        models_out[slot] = slot_cfg
    out["models"] = models_out

    mem_def = defaults["memory_management"]
    mem_in = out.get("memory_management") if isinstance(out.get("memory_management"), dict) else {}
    mem_out = dict(mem_def)
    for bool_key in ("unload_main_on_handoff", "reload_main_after_handoff"):
        if bool_key in mem_in:
            mem_out[bool_key] = bool(mem_in[bool_key])
    keep = str(mem_in.get("main_keep_alive", mem_def["main_keep_alive"])).strip()
    mem_out["main_keep_alive"] = keep if _KEEP_ALIVE_RE.fullmatch(keep) else mem_def["main_keep_alive"]
    mem_out["llama_server_port"] = _clamp_int(
        mem_in.get("llama_server_port"), 1024, 65535, mem_def["llama_server_port"]
    )
    if mem_out["llama_server_port"] in (80, 443, 6969):  # never collide with PixelBro's own ports
        mem_out["llama_server_port"] = mem_def["llama_server_port"]
    # SSRF / arbitrary-binary-execution guards: these two are never user-configurable.
    mem_out["ollama_host"] = mem_def["ollama_host"]
    mem_out["llama_server_bin"] = mem_def["llama_server_bin"]
    out["memory_management"] = mem_out

    ios_def = defaults["ios_server"]
    ios_in = out.get("ios_server") if isinstance(out.get("ios_server"), dict) else {}
    out["ios_server"] = {
        "host": ios_def["host"],
        "port": _clamp_int(ios_in.get("port"), 1024, 65535, ios_def["port"]),
        "code_rotation_seconds": _clamp_int(
            ios_in.get("code_rotation_seconds"), 30, 600, ios_def["code_rotation_seconds"]
        ),
    }
    return out


def save_settings(new_settings: Dict[str, Any]) -> Dict[str, Any]:
    current = get_settings()
    for k, v in new_settings.items():
        if isinstance(v, dict) and k in current and isinstance(current[k], dict):
            for sub_k, sub_v in v.items():
                if (
                    isinstance(sub_v, dict)
                    and sub_k in current[k]
                    and isinstance(current[k][sub_k], dict)
                ):
                    current[k][sub_k].update(sub_v)
                else:
                    current[k][sub_k] = sub_v
        else:
            current[k] = v

    # Security hardening: strict allow-list validation (SSRF, argv injection, resource exhaustion, inline-HTML safety)
    current = _sanitize_settings(current)

    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('config', ?)",
        (json.dumps(current),),
    )
    conn.commit()
    conn.close()
    return current


# ==================== USER PROFILES & DOSSIERS CRUD ====================
def _format_profile_row(row: Any, linked_devices: Optional[List[str]] = None) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["learned_traits"] = json.loads(d.get("learned_traits") or "[]")
        if not isinstance(d["learned_traits"], list):
            d["learned_traits"] = []
    except Exception:
        d["learned_traits"] = []
    try:
        d["style_requests"] = [str(x)[:200] for x in json.loads(d.get("style_requests") or "[]") if str(x).strip()][:8]
    except Exception:
        d["style_requests"] = []
    d["linked_devices"] = linked_devices if linked_devices is not None else []
    return d


def list_user_profiles() -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM user_profiles ORDER BY CASE WHEN profile_id = 'usr-host' THEN 0 ELSE 1 END, interaction_count DESC, id ASC"
    ).fetchall()
    dev_rows = conn.execute(
        "SELECT device_id, device_name, profile_id FROM remote_devices WHERE revoked = 0"
    ).fetchall()
    conn.close()

    dev_map: Dict[str, List[str]] = {"usr-host": ["Host MacBook Pro (M1 Pro)"]}
    for dr in dev_rows:
        pid = (dr["profile_id"] or "").strip()
        if pid:
            dev_map.setdefault(pid, []).append(dr["device_name"])

    return [_format_profile_row(r, dev_map.get(r["profile_id"], [])) for r in rows]


def get_user_profile(profile_id: str) -> Optional[Dict[str, Any]]:
    if not profile_id:
        return None
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM user_profiles WHERE profile_id = ?", (profile_id,)
    ).fetchone()
    if not row:
        conn.close()
        return None
    dev_rows = conn.execute(
        "SELECT device_name FROM remote_devices WHERE revoked = 0 AND profile_id = ?",
        (profile_id,),
    ).fetchall()
    conn.close()
    devs = [r["device_name"] for r in dev_rows]
    if profile_id == "usr-host":
        devs = ["Host MacBook Pro (M1 Pro)"] + devs
    return _format_profile_row(row, devs)


def create_user_profile(
    display_name: str,
    honorific: str = "Friend",
    role_relation: str = "Companion",
    humor_and_tone: str = "Witty, observant & adaptive",
    response_directive: str = "",
    bio_summary: str = "",
    learned_traits: Optional[List[str]] = None,
    avatar_color: str = "#ff1737",
    profile_id: Optional[str] = None,
) -> Dict[str, Any]:
    now = time.time()
    pid = profile_id or f"usr-{uuid.uuid4().hex[:8]}"
    traits_list = sanitize_traits(learned_traits)
    directive = response_directive.strip() or (
        f"Address as '{honorific or display_name}'. Adapt tone and humor naturally as PixelBro learns about {display_name}."
    )
    bio = bio_summary.strip() or (
        f"Profile initialized for {display_name} ({role_relation}). PixelBro will continuously evolve this dossier as {display_name} interacts."
    )

    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO user_profiles (
            profile_id, display_name, honorific, role_relation, humor_and_tone,
            response_directive, bio_summary, learned_traits, interaction_count, avatar_color, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
        """,
        (
            pid,
            display_name.strip() or "New User",
            honorific.strip() or "Friend",
            role_relation.strip() or "Companion",
            humor_and_tone.strip() or "Witty, observant & adaptive",
            directive,
            bio,
            json.dumps(traits_list),
            sanitize_avatar_color(avatar_color),
            now,
            now,
        ),
    )
    conn.commit()
    conn.close()
    return get_user_profile(pid) or {}


def update_user_profile(
    profile_id: str,
    display_name: Optional[str] = None,
    honorific: Optional[str] = None,
    role_relation: Optional[str] = None,
    humor_and_tone: Optional[str] = None,
    response_directive: Optional[str] = None,
    bio_summary: Optional[str] = None,
    learned_traits: Optional[List[str]] = None,
    avatar_color: Optional[str] = None,
    increment_interactions: int = 0,
    public_summary: Optional[str] = None,
    style_requests: Optional[List[str]] = None,
    clear_fields: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Empty text normally means "keep the current value" (background writers pass only what they changed).
    `clear_fields`: text fields a person emptied in an editor, which really are emptied."""
    current = get_user_profile(profile_id)
    if not current:
        return None
    if isinstance(style_requests, list):
        clean = [re.sub(r"\s+", " ", str(x)).strip()[:200] for x in style_requests if str(x).strip()][:8]
        conn = get_conn()
        conn.execute("UPDATE user_profiles SET style_requests = ? WHERE profile_id = ?", (json.dumps(clean), profile_id))
        conn.commit()
        conn.close()

    new_name = display_name.strip() if (display_name is not None and display_name.strip()) else current["display_name"]
    new_hon = honorific.strip() if (honorific is not None and honorific.strip()) else current["honorific"]
    if (
        (display_name is None or not display_name.strip() or display_name.strip() == current["display_name"])
        and new_name.lower() in _GENERIC_DISPLAY_NAMES
        and new_hon.lower() not in _GENERIC_HONORIFICS
    ):
        new_name = new_hon
    new_role = role_relation.strip() if (role_relation is not None and role_relation.strip()) else current["role_relation"]
    new_humor = humor_and_tone.strip() if (humor_and_tone is not None and humor_and_tone.strip()) else current["humor_and_tone"]
    new_dir = response_directive.strip() if response_directive is not None else current["response_directive"]
    new_bio = bio_summary.strip() if (bio_summary is not None and bio_summary.strip()) else current["bio_summary"]
    new_public = (
        public_summary.strip()[:600] if (public_summary is not None and public_summary.strip()) else (current.get("public_summary") or "")
    )
    new_traits = sanitize_traits(learned_traits) if isinstance(learned_traits, list) else current["learned_traits"]
    new_color = sanitize_avatar_color(avatar_color, current.get("avatar_color", _DEFAULT_AVATAR_COLOR)) if avatar_color else current.get("avatar_color", _DEFAULT_AVATAR_COLOR)
    new_count = int(current.get("interaction_count", 0)) + int(increment_interactions)
    now = time.time()
    cleared = set(clear_fields or ())
    if "role_relation" in cleared:
        new_role = ""
    if "humor_and_tone" in cleared:
        new_humor = ""
    if "bio_summary" in cleared:
        new_bio = ""
    if "public_summary" in cleared:
        new_public = ""

    conn = get_conn()
    conn.execute(
        """
        UPDATE user_profiles
        SET display_name = ?, honorific = ?, role_relation = ?, humor_and_tone = ?,
            response_directive = ?, bio_summary = ?, learned_traits = ?,
            interaction_count = ?, avatar_color = ?, updated_at = ?, public_summary = ?
        WHERE profile_id = ?
        """,
        (
            new_name,
            new_hon,
            new_role,
            new_humor,
            new_dir,
            new_bio,
            json.dumps(new_traits),
            new_count,
            new_color,
            now,
            new_public,
            profile_id,
        ),
    )
    conn.commit()
    conn.close()
    return get_user_profile(profile_id)


def merge_user_profiles(target_id: str, source_ids: List[str]) -> Optional[Dict[str, Any]]:
    """
    Folds each source profile into `target_id`: every row that names a source profile (devices, chat ownership,
    pictures, songs, videos, library files, ratings...) moves to the target, interaction counts add up, learned
    traits are combined, and the emptied source profiles are deleted. The Host and Guest profiles are never removed.
    """
    target = get_user_profile(target_id)
    if not target:
        return None
    sources = [s for s in dict.fromkeys(source_ids) if s and s != target_id and s not in ("usr-host", GUEST_PROFILE_ID)
               and get_user_profile(s)]
    if not sources:
        return target
    conn = get_conn()
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
        for table in tables:
            if table == "user_profiles" or not re.fullmatch(r"[A-Za-z0-9_]+", table):
                continue
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col in ("profile_id", "owner_profile_id"):
                if col not in cols:
                    continue
                for src in sources:
                    # OR IGNORE: rows that would clash with a target row (one rating per message) stay behind and go below
                    conn.execute(f"UPDATE OR IGNORE {table} SET {col} = ? WHERE {col} = ?", (target_id, src))
                    conn.execute(f"DELETE FROM {table} WHERE {col} = ?", (src,))
        conn.commit()
    finally:
        conn.close()
    traits = list(target.get("learned_traits") or [])
    styles = list(target.get("style_requests") or [])
    text = {k: str(target.get(k) or "").strip() for k in _MERGED_TEXT_FIELDS}
    count = 0
    for src in sources:
        prof = get_user_profile(src) or {}
        count += int(prof.get("interaction_count") or 0)
        for t in prof.get("learned_traits") or []:
            if t not in traits and not str(t).lower().startswith("paired via"):
                traits.append(t)
        for r in prof.get("style_requests") or []:
            if r not in styles:
                styles.append(r)
        # What PixelBro learned about them comes along: an empty or placeholder field takes the other profile's text,
        # two real ones are joined (the next dossier refresh rewrites them into one)
        for k, limit in _MERGED_TEXT_FIELDS.items():
            mine, theirs = text[k], str(prof.get(k) or "").strip()
            if not theirs or _placeholder_text(theirs) or theirs in mine:
                continue
            if not mine or _placeholder_text(mine):
                text[k] = theirs
            elif k != "response_directive":
                text[k] = f"{mine} {theirs}"[:limit]
        delete_user_profile(src)
    return update_user_profile(target_id, learned_traits=traits[:40], increment_interactions=count, style_requests=styles[:8],
                               **{k: v for k, v in text.items() if v and v != str(target.get(k) or "").strip()})


# Dossier text carried over by merge_user_profiles (field: max length)
# ------------------------------------------------------------------ hand-edited dossier fields (2026-11-24)
# A field a person edits by hand (Host web page, the person's own app) is pinned: the server's dossier keeper never
# rewrites it, so the edit stays exactly as written. Clearing a field in the editor hands it back to the keeper.
# Settings key "dossier_pins": {profile_id: {field: pinned_at}}.
PINNABLE_FIELDS = ("humor_and_tone", "bio_summary", "response_directive", "learned_traits", "public_summary")


def dossier_pins(profile_id: str) -> Dict[str, float]:
    try:
        conn = get_conn()
        row = conn.execute("SELECT value FROM settings WHERE key = 'dossier_pins'").fetchone()
        conn.close()
        return dict((json.loads(row["value"]) if row else {}).get(profile_id) or {})
    except Exception:
        return {}


def set_dossier_pins(profile_id: str, pin: List[str], unpin: List[str]) -> Dict[str, float]:
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = 'dossier_pins'").fetchone()
    data = json.loads(row["value"]) if row else {}
    mine = dict(data.get(profile_id) or {})
    now = time.time()
    for f in pin:
        if f in PINNABLE_FIELDS:
            mine[f] = now
    for f in unpin:
        mine.pop(f, None)
    if mine:
        data[profile_id] = mine
    else:
        data.pop(profile_id, None)
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('dossier_pins', ?)", (json.dumps(data),))
    conn.commit()
    conn.close()
    return mine


_MERGED_TEXT_FIELDS = {"bio_summary": 2000, "humor_and_tone": 1200, "response_directive": 1500, "public_summary": 800}
_PLACEHOLDER_RE = re.compile(r"^(connected via .{0,80}actively building|observing communication style|address as '.{0,80}'\. "
                             r"(pay close attention to their tone|adapt tone and humou?r naturally)|profile initiali[sz]ed for|"
                             r"witty, observant (&|and) adaptive\W*$)", re.I)


def _placeholder_text(t: str) -> bool:
    """The starter text a brand-new profile gets before PixelBro has learned anything."""
    return bool(_PLACEHOLDER_RE.match(t.strip()))


def delete_user_profile(profile_id: str) -> bool:
    if profile_id in ("usr-host", GUEST_PROFILE_ID):
        return False
    _ensure_guest_profile()
    conn = get_conn()
    # Never fall back to the Host profile: that would hand the Host's locked chats to the orphaned devices.
    conn.execute(
        "UPDATE remote_devices SET profile_id = ? WHERE profile_id = ?",
        (GUEST_PROFILE_ID, profile_id),
    )
    conn.execute("DELETE FROM user_profiles WHERE profile_id = ?", (profile_id,))
    conn.commit()
    conn.close()
    return True


# ==================== RAW ROWS (Host > Advanced > Database) ====================
_RAW_TABLES = {"devices": "remote_devices", "profiles": "user_profiles"}
# Shown as "set"/"empty" only: a token hash or device key never leaves the server, even to the Host page
_RAW_SECRET_COLUMNS = {"token_hash", "prev_token_hash", "device_pubkey"}
PROTECTED_PROFILE_IDS = ("usr-host", GUEST_PROFILE_ID)


def raw_table_rows(kind: str) -> Dict[str, Any]:
    """Every stored row of the device or profile table, all columns, secrets masked."""
    table = _RAW_TABLES[kind]
    conn = get_conn()
    cur = conn.execute(f"SELECT * FROM {table} ORDER BY id")
    columns = [d[0] for d in cur.description]
    rows = []
    for r in cur.fetchall():
        row = dict(r)
        for c in _RAW_SECRET_COLUMNS & row.keys():
            row[c] = "set" if row[c] else ""
        rows.append(row)
    conn.close()
    return {"table": table, "columns": columns, "rows": rows}


def hard_delete_device(device_id: str) -> bool:
    """Removes a device row outright (revoking only marks it). Its sign-in stops working at once."""
    conn = get_conn()
    n = conn.execute("DELETE FROM remote_devices WHERE device_id = ?", (device_id,)).rowcount
    conn.commit()
    conn.close()
    return n > 0


def hard_delete_profile(profile_id: str) -> bool:
    """Removes a person's row and their hand-kept dossier pins; devices signed in as them move to Guest."""
    if profile_id in PROTECTED_PROFILE_IDS or not get_user_profile(profile_id):
        return False
    delete_user_profile(profile_id)
    set_dossier_pins(profile_id, [], list(PINNABLE_FIELDS))
    return True


# ==================== REMOTE DEVICES & PERMISSIONS CRUD ====================
def register_remote_device(
    device_name: str,
    user_agent: str,
    client_ip: str,
    allow_admin: bool = False,
    allow_show_code: bool = False,
    profile_id: Optional[str] = None,
    device_pubkey: str = "",
) -> Dict[str, Any]:
    """
    Creates a new persistent trusted device record, automatically creates or links a
    User Profile for this device/person, and returns both the DB row and `raw_token`.
    """
    raw_token = _new_device_token()
    token_hash = _hash_token(raw_token)
    device_id = f"dev-{uuid.uuid4().hex[:10]}"
    now = time.time()

    resolved_profile_id = (profile_id or "").strip()
    if not resolved_profile_id:
        clean_user_label = device_name.split("(")[0].strip() or "Remote User"
        created_prof = create_user_profile(
            display_name=clean_user_label,
            honorific=clean_user_label or "Friend",  # their whole name (not just its first word: "Master Chief", not "Master")
            role_relation="Paired Remote User",
            humor_and_tone="Observing communication style & humor...",
            response_directive=(
                f"Address as '{clean_user_label}'. Pay close attention to their tone, humor, sarcasm, and interests, "
                f"and respond naturally in PixelBro's witty persona."
            ),
            bio_summary=f"Connected via {device_name}. PixelBro is actively building a personal dossier from conversations.",
            learned_traits=[f"Paired via {device_name}"],
            avatar_color="#3b82f6",
        )
        resolved_profile_id = created_prof.get("profile_id", "usr-host")

    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO remote_devices (
            device_id, device_name, token_hash, user_agent, last_ip, allow_admin, allow_show_code, profile_id, revoked,
            first_paired_at, last_seen_at, prev_token_hash, token_rotated_at, current_token_used, ua_family,
            device_pubkey, key_bound_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, '', ?, 0, ?, ?, ?)
        """,
        (
            device_id,
            device_name,
            token_hash,
            user_agent[:250],
            client_ip,
            1 if allow_admin else 0,
            1 if allow_show_code else 0,
            resolved_profile_id,
            now,
            now,
            now,
            ua_family(user_agent),
            device_pubkey or "",
            now if device_pubkey else 0,
        ),
    )
    row_id = cur.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM remote_devices WHERE id = ?", (row_id,)).fetchone()
    conn.close()
    out = _public_device(row)
    out["raw_token"] = raw_token
    return out


_TOUCH_INTERVAL_SEC = 10.0


# ==================== DEVICE TOKEN ROTATION & COPY DETECTION ====================
# Device cookies are refresh-style tokens: while a device is active the token is replaced every
# TOKEN_ROTATE_SEC, and the previous one is remembered. A copied cookie therefore stops working at the
# next rotation, and if BOTH the old and the new token are used (two devices holding the same cookie),
# the device is revoked and the Host is alerted.
TOKEN_ROTATE_SEC = 10 * 60
TOKEN_GRACE_SEC = 90  # in-flight requests that still carry the token that was just rotated out
DEVICE_COOKIE_MAX_AGE = 30 * 24 * 3600  # rolling; refreshed on every rotation
# Key-bound devices: the cookie is only good for this long after the last signed renewal.
KEY_SESSION_TTL_SEC = 20 * 60


def _new_device_token() -> str:
    return f"jrv_{secrets.token_urlsafe(36)}"


def ua_family(user_agent: str) -> str:
    """Coarse device type from the User-Agent; a token presented from a different family is refused."""
    ua = (user_agent or "").lower()
    if "iphone" in ua or "ipod" in ua:
        return "iphone"
    if "ipad" in ua:
        return "ipad"
    if "android" in ua:
        return "android"
    if "macintosh" in ua or "mac os x" in ua:
        # iPadOS Safari presents a Mac user agent by default, so the two are treated as one family.
        return "mac"
    if "windows" in ua:
        return "windows"
    if "cros" in ua:
        return "chromeos"
    if "linux" in ua:
        return "linux"
    return "other"


def _families_compatible(stored: str, current: str) -> bool:
    if not stored or not current:
        return True
    pair = {stored, current}
    return stored == current or pair == {"mac", "ipad"}


def _public_device(row: Any) -> Dict[str, Any]:
    out = dict(row)
    out.pop("token_hash", None)
    out.pop("prev_token_hash", None)
    out["key_bound"] = bool(out.get("device_pubkey"))
    out.pop("device_pubkey", None)
    return out


def authenticate_device_token(
    raw_token: str, client_ip: str = "", user_agent: str = "", allow_rotation: bool = True
) -> Dict[str, Any]:
    """
    Validates a device cookie. Returns {"status", "device", "new_token"}:
      ok              valid current token
      rotated         valid; `new_token` must be sent back as the new cookie
      grace           the token rotated out moments ago (parallel in-flight request); accepted
      clone_detected  old token reused after the new one was used -> device revoked
      device_mismatch token presented from a different device type -> refused
      invalid         unknown / revoked token
    """
    result: Dict[str, Any] = {"status": "invalid", "device": None, "new_token": None}
    if not raw_token or len(raw_token) > 256:
        return result
    h = _hash_token(raw_token)
    family = ua_family(user_agent)
    now = time.time()
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM remote_devices WHERE token_hash = ? AND revoked = 0", (h,)).fetchone()
        is_current = row is not None
        if not row:
            row = conn.execute(
                "SELECT * FROM remote_devices WHERE prev_token_hash = ? AND prev_token_hash != '' AND revoked = 0", (h,)
            ).fetchone()
        if not row:
            return result

        if not _families_compatible(row["ua_family"] or "", family):
            add_security_audit_log(
                event_type="DEVICE_TOKEN_WRONG_DEVICE",
                client_ip=client_ip,
                user_agent=user_agent,
                detail=f"Cookie for '{row['device_name']}' (a {row['ua_family']} device) was presented from a "
                f"different device type ({family}). Request refused.",
            )
            result["status"] = "device_mismatch"
            return result

        rotated_at = float(row["token_rotated_at"] or 0)
        updates: Dict[str, Any] = {}
        status = "ok"
        new_token: Optional[str] = None

        key_bound = bool(row["device_pubkey"] or "")
        if key_bound:
            # Renewal happens only through a signed key login (issue_device_session), never silently.
            allow_rotation = False
            if now - rotated_at > KEY_SESSION_TTL_SEC:
                result.update(status="expired", device=_public_device(row))
                return result

        if not is_current:
            if now - rotated_at <= TOKEN_GRACE_SEC:
                status = "grace"
            elif int(row["current_token_used"] or 0):
                # Both the old and the new token have been used: two holders of one cookie.
                conn.execute("UPDATE remote_devices SET revoked = 1 WHERE id = ?", (row["id"],))
                conn.commit()
                add_security_audit_log(
                    event_type="DEVICE_COOKIE_CLONE_DETECTED",
                    client_ip=client_ip,
                    user_agent=user_agent,
                    detail=f"'{row['device_name']}' ({row['device_id']}) presented a retired cookie after its replacement "
                    f"was already in use. The cookie was copied; the device has been revoked and must re-pair.",
                )
                result.update(status="clone_detected", device=_public_device(row))
                return result
            elif allow_rotation:
                # The device never received its last rotated cookie (e.g. lost response); rotate again.
                status = "rotated"
            elif key_bound:
                # Key-bound devices renew strictly via signed key-login; retired tokens past grace are invalid.
                return result
            else:
                status = "grace"
        else:
            if not int(row["current_token_used"] or 0):
                updates["current_token_used"] = 1
            if allow_rotation and (rotated_at == 0 or now - rotated_at >= TOKEN_ROTATE_SEC):
                status = "rotated"

        if status == "rotated":
            new_token = _new_device_token()
            updates.update(
                token_hash=_hash_token(new_token),
                prev_token_hash=h,
                token_rotated_at=now,
                current_token_used=0,
            )
        if not (row["ua_family"] or ""):
            updates["ua_family"] = family  # devices paired before family binding adopt it on first use

        stale = (now - float(row["last_seen_at"] or 0)) >= _TOUCH_INTERVAL_SEC
        new_ip = client_ip or row["last_ip"]
        if stale or new_ip != row["last_ip"] or updates:
            updates.update(last_seen_at=now, last_ip=new_ip, user_agent=(user_agent or row["user_agent"] or "")[:250])
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE remote_devices SET {cols} WHERE id = ?", (*updates.values(), row["id"]))
            conn.commit()
            row = conn.execute("SELECT * FROM remote_devices WHERE id = ?", (row["id"],)).fetchone()
        result.update(status=status, device=_public_device(row), new_token=new_token)
        return result
    finally:
        conn.close()


def device_cookie_known(raw_token: str, user_agent: str = "") -> bool:
    """Read-only: does this cookie belong to a paired (non-revoked) device whose device family matches,
    and is NOT a retired/cloned previous token past the rotation grace window? Used by the security sentinel
    so a household phone on a new mobile network can recover without letting a stolen retired cookie unblock
    an attacker's IP."""
    if not raw_token or len(raw_token) > 256:
        return False
    h = _hash_token(raw_token)
    family = ua_family(user_agent) if user_agent else ""
    now = time.time()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT token_hash, prev_token_hash, token_rotated_at, current_token_used, ua_family "
            "FROM remote_devices WHERE revoked = 0 AND (token_hash = ? OR (prev_token_hash = ? AND prev_token_hash != ''))",
            (h, h),
        ).fetchone()
        if not row:
            return False
        if family and not _families_compatible(row["ua_family"] or "", family):
            return False
        if row["token_hash"] == h:
            return True
        # Previous token only qualifies during the brief rotation grace window while the new token is unused
        if int(row["current_token_used"] or 0):
            return False
        return (now - float(row["token_rotated_at"] or 0)) <= TOKEN_GRACE_SEC
    finally:
        conn.close()


def get_device_pubkey(device_id: str) -> str:
    conn = get_conn()
    row = conn.execute(
        "SELECT device_pubkey FROM remote_devices WHERE device_id = ? AND revoked = 0", (device_id or "",)
    ).fetchone()
    conn.close()
    return (row["device_pubkey"] or "") if row else ""


def bind_device_key(device_id: str, pubkey_b64: str) -> str:
    """Stores a device's public key once. Returns 'bound', 'already_bound' or 'missing'."""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT device_pubkey FROM remote_devices WHERE device_id = ? AND revoked = 0", (device_id,)
        ).fetchone()
        if not row:
            return "missing"
        if row["device_pubkey"]:
            return "already_bound"
        conn.execute(
            "UPDATE remote_devices SET device_pubkey = ?, key_bound_at = ?, token_rotated_at = ? WHERE device_id = ?",
            (pubkey_b64, time.time(), time.time(), device_id),
        )
        conn.commit()
        return "bound"
    finally:
        conn.close()


def issue_device_session(device_id: str) -> Optional[str]:
    """
    New session cookie for a device that just proved possession of its key. The previous token is kept
    as `prev_token_hash`, so a copied cookie that is used afterwards still triggers clone detection.
    """
    new_token = _new_device_token()
    now = time.time()
    conn = get_conn()
    try:
        cur = conn.execute(
            """
            UPDATE remote_devices
            SET prev_token_hash = token_hash, token_hash = ?, token_rotated_at = ?, current_token_used = 0, last_seen_at = ?
            WHERE device_id = ? AND revoked = 0
            """,
            (_hash_token(new_token), now, now, device_id),
        )
        conn.commit()
        return new_token if cur.rowcount else None
    finally:
        conn.close()


def get_active_device(device_id: str) -> Optional[Dict[str, Any]]:
    """Live device record by id (None if revoked). Used to re-check open WebSocket sessions."""
    if not device_id:
        return None
    conn = get_conn()
    row = conn.execute("SELECT * FROM remote_devices WHERE device_id = ? AND revoked = 0", (device_id,)).fetchone()
    conn.close()
    return _public_device(row) if row else None


def set_device_op_mode(device_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
    """Switch OP mode for a device the Host has allowed it for. None if not allowed (or no such device)."""
    conn = get_conn()
    row = conn.execute(
        "SELECT COALESCE(allow_op, 0) AS allow_op FROM remote_devices WHERE device_id = ? AND revoked = 0", (device_id,)
    ).fetchone()
    if not row or (enabled and not row["allow_op"]):
        conn.close()
        return None
    conn.execute("UPDATE remote_devices SET op_mode = ? WHERE device_id = ?", (1 if enabled else 0, device_id))
    conn.commit()
    conn.close()
    return next((d for d in list_remote_devices() if d["device_id"] == device_id), None)


def list_remote_devices() -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, device_id, device_name, user_agent, last_ip, allow_admin, allow_show_code, COALESCE(allow_op, 0) AS allow_op, COALESCE(op_mode, 0) AS op_mode, profile_id, revoked, first_paired_at, last_seen_at, (COALESCE(device_pubkey, '') != '') AS key_bound "
        "FROM remote_devices WHERE revoked = 0 ORDER BY last_seen_at DESC"
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        prof = get_user_profile(d.get("profile_id") or "")
        d["profile_name"] = prof["display_name"] if prof else "Unassigned"
        out.append(d)
    return out


def update_remote_device_permissions(
    device_id: str,
    allow_admin: Optional[bool] = None,
    allow_show_code: Optional[bool] = None,
    device_name: Optional[str] = None,
    profile_id: Optional[str] = None,
    allow_op: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM remote_devices WHERE device_id = ? AND revoked = 0", (device_id,)
    ).fetchone()
    if not row:
        conn.close()
        return None

    new_admin = row["allow_admin"] if allow_admin is None else (1 if allow_admin else 0)
    current_show_code = row["allow_show_code"] if "allow_show_code" in row.keys() else 0
    new_show_code = current_show_code if allow_show_code is None else (1 if allow_show_code else 0)
    new_name = (device_name.strip() if device_name and device_name.strip() else row["device_name"])
    current_prof_id = row["profile_id"] if "profile_id" in row.keys() else ""
    new_prof_id = current_prof_id
    if profile_id is not None and profile_id.strip():
        candidate = profile_id.strip()
        valid = conn.execute(
            "SELECT 1 FROM user_profiles WHERE profile_id = ?", (candidate,)
        ).fetchone()
        if not valid:
            conn.close()
            return None
        new_prof_id = candidate

    conn.execute(
        "UPDATE remote_devices SET allow_admin = ?, allow_show_code = ?, device_name = ?, profile_id = ? WHERE device_id = ?",
        (new_admin, new_show_code, new_name, new_prof_id, device_id),
    )
    if allow_op is not None:
        # Taking the permission away also drops the device out of OP mode immediately
        conn.execute(
            "UPDATE remote_devices SET allow_op = ?, op_mode = CASE WHEN ? = 1 THEN op_mode ELSE 0 END WHERE device_id = ?",
            (1 if allow_op else 0, 1 if allow_op else 0, device_id),
        )
    conn.commit()
    updated = conn.execute(
        "SELECT id, device_id, device_name, user_agent, last_ip, allow_admin, allow_show_code, COALESCE(allow_op, 0) AS allow_op, COALESCE(op_mode, 0) AS op_mode, profile_id, revoked, first_paired_at, last_seen_at, (COALESCE(device_pubkey, '') != '') AS key_bound "
        "FROM remote_devices WHERE device_id = ?",
        (device_id,),
    ).fetchone()
    conn.close()
    if not updated:
        return None
    d = dict(updated)
    prof = get_user_profile(d.get("profile_id") or "")
    d["profile_name"] = prof["display_name"] if prof else "Unassigned"
    return d


def revoke_remote_device(device_id: str) -> bool:
    conn = get_conn()
    conn.execute("UPDATE remote_devices SET revoked = 1 WHERE device_id = ?", (device_id,))
    conn.commit()
    conn.close()
    return True


# ==================== TASKS CRUD ====================
def list_tasks() -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM tasks ORDER BY completed ASC, CASE priority WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, id DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# The profile a request is acting for. Set once per request (API handler / chat pipeline) so anything
# created while handling it, including tasks and memories PixelBro adds on someone's behalf, is
# attributed to them without threading a parameter through every helper.
ACTING_PROFILE: ContextVar[str] = ContextVar("acting_profile", default="")
# Where that request happens: "household" (a shared chat or the app's own forms) or "personal" (the person's own locked
# chat). Tasks and facts PixelBro saves from a locked chat stay private to that person.
ACTING_SCOPE: ContextVar[str] = ContextVar("acting_scope", default="household")
# The person's message being answered: pictures, songs and videos made for it remember it (the gallery's "Find in
# chat"). Background jobs copy it along with the rest of the context when they start.
REQUEST_MESSAGE_ID: ContextVar[int] = ContextVar("request_message_id", default=0)
HOST_PROFILE_ID = "usr-host"


def task_visible(task: Dict[str, Any], profile_id: str, is_host: bool) -> bool:
    """Household tasks are everyone's list; a personal one only its creator's (and the Host's)."""
    if is_host or (task.get("visibility") or "household") != "personal":
        return True
    return bool(profile_id) and (task.get("created_by") or "") == profile_id


def tasks_visible_to(profile_id: str, is_host: bool, tasks: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    return [t for t in (list_tasks() if tasks is None else tasks) if task_visible(t, profile_id, is_host)]


def memories_visible_to(profile_id: str, is_host: bool, mems: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Household notes: the Host's (and older unattributed ones) are for everyone; anyone else's only for themselves."""
    mems = list_memories() if mems is None else mems
    if is_host:
        return mems
    allowed = {HOST_PROFILE_ID, ""} | ({profile_id} if profile_id else set())
    return [m for m in mems if (m.get("created_by") or "") in allowed]


def may_delete_item(created_by: str, profile_id: str, is_host: bool) -> bool:
    """Shared household lists: anyone may read and tick off items, but only the Host or the creator deletes.
    Items from before creators were recorded (created_by '') are Host-only."""
    return bool(is_host or profile_id == HOST_PROFILE_ID or (created_by and created_by == profile_id))


def add_task(
    title: str,
    category: str = "General",
    priority: str = "normal",
    due_date: str = "Today",
    created_by: Optional[str] = None,
    visibility: Optional[str] = None,
) -> Dict[str, Any]:
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    vis = visibility or ("personal" if ACTING_SCOPE.get() == "personal" else "household")
    cur.execute(
        "INSERT INTO tasks (title, category, priority, due_date, completed, created_at, created_by, visibility) "
        "VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
        (title, category, priority, due_date, now, created_by if created_by is not None else ACTING_PROFILE.get(),
         vis if vis in ("personal", "household") else "household"),
    )
    task_id = cur.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    conn.close()
    return dict(row)


def toggle_task(task_id: int, completed: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not row:
        conn.close()
        return None
    new_val = (0 if row["completed"] else 1) if completed is None else (1 if completed else 0)
    conn.execute("UPDATE tasks SET completed = ? WHERE id = ?", (new_val, task_id))
    conn.commit()
    updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    conn.close()
    return dict(updated)


def get_task(task_id: int) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def delete_task(task_id: int) -> bool:
    """True if a task was deleted (False: no such task)."""
    conn = get_conn()
    cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()
    return cur.rowcount > 0


# ==================== MEMORIES CRUD ====================
def list_memories() -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM memories ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def clean_memory_tag(tag: Any) -> str:
    """A tag is a short label (letters, digits, spaces, - and _), never free text that could reshape the prompt."""
    t = re.sub(r"[^A-Za-z0-9 _-]+", "", str(tag or "")).strip()[:24]
    return t or "note"


def clean_memory_text(content: Any) -> str:
    """One line: a memory can't open new sections or fake headers in the prompt it's quoted in."""
    return re.sub(r"\s+", " ", str(content or "")).replace("===", "=").strip()[:1000]


def trusted_memories(speaker_profile_id: str = "") -> List[Dict[str, Any]]:
    """The memories that may reach a chat prompt: the speaker's own, plus the Host's (and older ones from before
    authors were recorded, which only the Host could add). Memories other people added never reach anyone else's
    prompt, so nobody can plant instructions in someone else's chats."""
    allowed = {HOST_PROFILE_ID, ""}
    if speaker_profile_id:
        allowed.add(speaker_profile_id)
    return [m for m in list_memories() if (m.get("created_by") or "") in allowed]


def add_memory(content: str, tag: str = "note", created_by: Optional[str] = None) -> Dict[str, Any]:
    content = clean_memory_text(content)
    tag = clean_memory_tag(tag)
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    cur.execute(
        "INSERT INTO memories (content, tag, created_at, created_by) VALUES (?, ?, ?, ?)",
        # Unknown author: recorded as a guest's (never '', which means an old Host-era memory and is trusted)
        (content, tag, now, (created_by if created_by is not None else ACTING_PROFILE.get()) or GUEST_PROFILE_ID),
    )
    mem_id = cur.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
    conn.close()
    return dict(row)


def get_memory(mem_id: int) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def delete_memory(mem_id: int) -> bool:
    """True if a memory was deleted (False: no such memory)."""
    conn = get_conn()
    cur = conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
    conn.commit()
    conn.close()
    return cur.rowcount > 0


# ==================== CHAT THREADS & MESSAGES CRUD ====================
_EPHEMERAL_MESSAGES: Dict[str, List[Dict[str, Any]]] = {}
_EPHEMERAL_MSG_ID_SEQ: int = 1_000_000


def _format_chat_thread_row(row: Any, profiles_map: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    d = dict(row)
    d["is_locked"] = bool(d.get("is_locked", 0))
    d["is_ephemeral"] = bool(d.get("is_ephemeral", 0))
    if not (d.get("icon") or "").strip():
        if d["is_ephemeral"]:
            d["icon"] = "🕶️"
        elif d["is_locked"]:
            d["icon"] = "🔒"
        else:
            d["icon"] = "💬"
    d["is_archived"] = bool(d.get("is_archived", 0))
    owner_id = d.get("owner_profile_id") or "usr-host"
    prof = (profiles_map or {}).get(owner_id) or get_user_profile(owner_id)
    owner_name = "Host"
    owner_username = "Host"
    if prof:
        owner_name = prof.get("honorific") or prof.get("display_name") or "User"
        owner_username = prof.get("display_name") or owner_name
    d["owner_name"] = owner_name
    d["owner_username"] = owner_username
    return d


def _strip_title_suffix(title: str) -> str:
    """Strips a trailing numeric disambiguation suffix like ' (2)' in O(n) time."""
    if title.endswith(")"):
        idx = title.rfind("(")
        if idx != -1 and title[idx + 1 : -1].isdigit():
            return title[:idx].strip()
    return title


def unique_chat_title(title: str, exclude_chat_id: Optional[str] = None) -> str:
    """
    Returns `title`, or `title (2)`, `title (3)`... if another chat (active or archived) already uses it.
    Comparison is case-insensitive; the result stays within the 80-char title limit.
    """
    clean = (title or "").strip()[:80] or "New Chat"
    conn = get_conn()
    rows = conn.execute(
        "SELECT title FROM chat_threads WHERE chat_id != ?", (exclude_chat_id or "",)
    ).fetchall()
    conn.close()
    taken = {(r["title"] or "").strip().lower() for r in rows}
    if clean.lower() not in taken:
        return clean
    base = _strip_title_suffix(clean) or "New Chat"
    n = 2
    while True:
        suffix = f" ({n})"
        candidate = base[: 80 - len(suffix)].rstrip() + suffix
        if candidate.lower() not in taken:
            return candidate
        n += 1


def can_access_chat_thread(thread: Optional[Dict[str, Any]], profile_id: str, is_host: bool) -> bool:
    """
    Checks if a client (profile_id, is_host) is permitted to view/interact with a chat thread:
    - Main Neural Channel (`chat-main`) is always shared and accessible to all authenticated profiles.
    - Host computer (`is_host=True`) can always see and access all chats (shared or locked).
    - Unlocked chats (`is_locked=False`) are visible to all authenticated profiles.
    - Locked chats (`is_locked=True`) are strictly visible ONLY to `owner_profile_id` and the Host computer.
    """
    if not thread:
        return False
    if thread.get("is_archived"):
        # Archived chats are only reachable through the Host's archive endpoints
        return False
    if thread.get("chat_id") == "chat-main":
        return True
    if is_host:
        return True
    if not bool(thread.get("is_locked")):
        return True
    return (thread.get("owner_profile_id") or "usr-host") == (profile_id or "")


def get_chat_thread(chat_id: str) -> Optional[Dict[str, Any]]:
    if not chat_id:
        return None
    conn = get_conn()
    row = conn.execute("SELECT * FROM chat_threads WHERE chat_id = ?", (chat_id,)).fetchone()
    msg_cnt = 0
    if row:
        cnt_row = conn.execute(
            "SELECT COUNT(*) as cnt FROM messages WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        msg_cnt = int(cnt_row["cnt"]) if cnt_row else 0
    conn.close()
    if not row:
        return None
    out = _format_chat_thread_row(row)
    if out.get("is_ephemeral"):
        out["message_count"] = len(_EPHEMERAL_MESSAGES.get(chat_id, []))
    else:
        out["message_count"] = msg_cnt
    return out


def list_chat_threads(profile_id: str = GUEST_PROFILE_ID, is_host: bool = False) -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM chat_threads WHERE COALESCE(is_archived, 0) = 0 "
        "ORDER BY CASE WHEN chat_id = 'chat-main' THEN 0 ELSE 1 END, updated_at DESC, id ASC"
    ).fetchall()
    cnt_rows = conn.execute(
        "SELECT chat_id, COUNT(*) as cnt FROM messages GROUP BY chat_id"
    ).fetchall()
    conn.close()

    counts_map = {r["chat_id"]: int(r["cnt"]) for r in cnt_rows if r["chat_id"]}
    profiles_list = list_user_profiles()
    profiles_map = {p["profile_id"]: p for p in profiles_list}

    out: List[Dict[str, Any]] = []
    for r in rows:
        formatted = _format_chat_thread_row(r, profiles_map)
        if formatted.get("is_ephemeral"):
            formatted["message_count"] = len(_EPHEMERAL_MESSAGES.get(formatted["chat_id"], []))
        else:
            formatted["message_count"] = counts_map.get(formatted["chat_id"], 0)
        if can_access_chat_thread(formatted, profile_id, is_host):
            out.append(formatted)
    return out


def create_chat_thread(
    title: str = "New Chat",
    owner_profile_id: str = "usr-host",
    is_locked: bool = False,
    icon: str = "",
    chat_id: Optional[str] = None,
    is_ephemeral: bool = False,
) -> Dict[str, Any]:
    now = time.time()
    cid = (chat_id or "").strip() or f"chat-{uuid.uuid4().hex[:8]}"
    if is_ephemeral:
        clean_title = (title or "").strip() or "Private (No Memory)"
        clean_icon = (icon or "").strip() or "🕶️"
        locked_val = 1
    else:
        clean_title = (title or "").strip() or ("Private Channel" if is_locked else "New Chat")
        clean_icon = (icon or "").strip() or ("🔒" if is_locked else "💬")
        locked_val = 1 if is_locked else 0
    clean_title = unique_chat_title(clean_title)
    owner_id = (owner_profile_id or "").strip() or "usr-host"

    conn = get_conn()
    conn.execute(
        """
        INSERT INTO chat_threads (chat_id, title, icon, owner_profile_id, is_locked, is_ephemeral, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (cid, clean_title[:80], clean_icon[:16], owner_id, locked_val, 1 if is_ephemeral else 0, now, now),
    )
    conn.commit()
    conn.close()
    if is_ephemeral:
        _EPHEMERAL_MESSAGES[cid] = []
    return get_chat_thread(cid) or {}


def update_chat_thread(
    chat_id: str,
    title: Optional[str] = None,
    is_locked: Optional[bool] = None,
    owner_profile_id: Optional[str] = None,
    icon: Optional[str] = None,
    is_ephemeral: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    current = get_chat_thread(chat_id)
    if not current:
        return None
    new_title = current["title"]
    if title is not None and title.strip() and title.strip()[:80] != current["title"]:
        new_title = unique_chat_title(title, exclude_chat_id=chat_id)
    if chat_id == "chat-main":
        new_locked = False
        new_ephemeral = False
        new_owner = "usr-host"
    else:
        new_ephemeral = bool(current.get("is_ephemeral")) if is_ephemeral is None else bool(is_ephemeral)
        new_locked = bool(current["is_locked"]) if is_locked is None else bool(is_locked)
        if new_ephemeral:
            new_locked = True
        new_owner = (
            owner_profile_id.strip()
            if (owner_profile_id is not None and owner_profile_id.strip())
            else current["owner_profile_id"]
        )
    new_icon = (
        icon.strip()[:16]
        if (icon is not None and icon.strip())
        else (current.get("icon") or ("🕶️" if new_ephemeral else ("🔒" if new_locked else "💬")))
    )
    now = time.time()

    conn = get_conn()
    # Transitioning to ephemeral: purge disk messages table for this thread immediately
    if new_ephemeral and not bool(current.get("is_ephemeral")):
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        _EPHEMERAL_MESSAGES[chat_id] = []
    conn.execute(
        """
        UPDATE chat_threads
        SET title = ?, icon = ?, is_locked = ?, is_ephemeral = ?, owner_profile_id = ?, updated_at = ?
        WHERE chat_id = ?
        """,
        (new_title, new_icon, 1 if new_locked else 0, 1 if new_ephemeral else 0, new_owner, now, chat_id),
    )
    conn.commit()
    conn.close()
    return get_chat_thread(chat_id)


def archive_chat_thread(chat_id: str, archived_by: str) -> bool:
    """Soft-deletes a chat: hidden from every device, messages and images kept for the Host to review."""
    if not chat_id or chat_id == "chat-main":
        return False
    conn = get_conn()
    cur = conn.execute(
        "UPDATE chat_threads SET is_archived = 1, archived_at = ?, archived_by = ? WHERE chat_id = ? AND is_ephemeral = 0",
        (time.time(), (archived_by or "")[:120], chat_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def list_archived_chat_threads() -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM chat_threads WHERE is_archived = 1 ORDER BY archived_at DESC"
    ).fetchall()
    cnt_rows = conn.execute("SELECT chat_id, COUNT(*) as cnt FROM messages GROUP BY chat_id").fetchall()
    conn.close()
    counts = {r["chat_id"]: int(r["cnt"]) for r in cnt_rows if r["chat_id"]}
    profiles_map = {p["profile_id"]: p for p in list_user_profiles()}
    out = []
    for r in rows:
        d = _format_chat_thread_row(r, profiles_map)
        d["message_count"] = counts.get(d["chat_id"], 0)
        out.append(d)
    return out


def restore_chat_thread(chat_id: str) -> Optional[Dict[str, Any]]:
    """Brings an archived chat back, renumbering its title if the name was reused meanwhile."""
    current = get_chat_thread(chat_id)
    if not current or not current.get("is_archived"):
        return None
    new_title = unique_chat_title(current["title"], exclude_chat_id=chat_id)
    conn = get_conn()
    conn.execute(
        "UPDATE chat_threads SET is_archived = 0, archived_at = 0, archived_by = '', title = ?, updated_at = ? WHERE chat_id = ?",
        (new_title, time.time(), chat_id),
    )
    conn.commit()
    conn.close()
    return get_chat_thread(chat_id)


def delete_chat_thread(chat_id: str) -> bool:
    if not chat_id or chat_id == "chat-main":
        return False
    _EPHEMERAL_MESSAGES.pop(chat_id, None)
    purge_ephemeral_images(chat_id)
    purge_ephemeral_tracks(chat_id)
    purge_ephemeral_videos(chat_id)
    conn = get_conn()
    conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM chat_threads WHERE chat_id = ?", (chat_id,))
    conn.commit()
    conn.close()
    return True


def list_messages(limit: int = 60, chat_id: Optional[str] = None) -> List[Dict[str, Any]]:
    resolved_chat_id = (chat_id or "").strip() or "chat-main"
    thread = get_chat_thread(resolved_chat_id) if resolved_chat_id else None
    if thread and thread.get("is_ephemeral"):
        raw_list = _EPHEMERAL_MESSAGES.get(resolved_chat_id, [])
        sliced = raw_list[-limit:] if limit > 0 else raw_list
        return [dict(m, metadata=dict(m.get("metadata") or {})) for m in sliced]

    conn = get_conn()
    if chat_id:
        rows = conn.execute(
            "SELECT * FROM (SELECT * FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
            (chat_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM (SELECT * FROM messages ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
            (limit,),
        ).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        if not d.get("chat_id"):
            d["chat_id"] = "chat-main"
        try:
            d["metadata"] = json.loads(d.get("metadata") or "{}")
        except Exception:
            d["metadata"] = {}
        d["metadata"]["chat_id"] = d["chat_id"]
        out.append(d)
    return out


def list_profile_messages(profile_id: str, limit: int = 800) -> List[Dict[str, Any]]:
    """
    One person's own messages across every saved chat, oldest first (the newest `limit` of them), each tagged with
    whether its chat is locked. Temporary chats live only in memory and are never included. Messages written
    before profiles existed carry no profile id and count as the Host's.
    """
    conn = get_conn()
    try:
        who = "(json_extract(m.metadata, '$.profile_id') = ?" + (
            " OR COALESCE(json_extract(m.metadata, '$.profile_id'), '') = '')" if profile_id == "usr-host" else ")"
        )
        rows = conn.execute(
            "SELECT * FROM (SELECT m.content, m.created_at, m.chat_id, m.id, COALESCE(t.is_locked, 0) AS is_locked "
            "FROM messages m LEFT JOIN chat_threads t ON t.chat_id = m.chat_id "
            f"WHERE m.role = 'user' AND COALESCE(t.is_ephemeral, 0) = 0 AND {who} "
            "ORDER BY m.id DESC LIMIT ?) ORDER BY id ASC",
            (profile_id, limit),
        ).fetchall()
    finally:
        conn.close()
    return [
        {"content": r["content"] or "", "created_at": r["created_at"], "chat_id": r["chat_id"] or "chat-main",
         "is_locked": bool(r["is_locked"])}
        for r in rows
    ]


def count_messages(chat_id: str) -> int:
    """How many messages a chat has (the chat pipeline anchors its history window on this)."""
    resolved_chat_id = (chat_id or "").strip() or "chat-main"
    thread = get_chat_thread(resolved_chat_id)
    if thread and thread.get("is_ephemeral"):
        return len(_EPHEMERAL_MESSAGES.get(resolved_chat_id, []))
    conn = get_conn()
    n = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?", (resolved_chat_id,)).fetchone()[0]
    conn.close()
    return int(n)


def add_message(
    role: str,
    content: str,
    metadata: Optional[Dict[str, Any]] = None,
    chat_id: str = "chat-main",
) -> Dict[str, Any]:
    global _EPHEMERAL_MSG_ID_SEQ
    resolved_chat_id = (chat_id or "").strip() or "chat-main"
    meta_dict = dict(metadata or {})
    meta_dict["chat_id"] = resolved_chat_id
    if role == "assistant" and not meta_dict.get("request_message_id") and any(
            meta_dict.get(k) for k in ("image_url", "audio_url", "video_url")) and REQUEST_MESSAGE_ID.get():
        meta_dict["request_message_id"] = REQUEST_MESSAGE_ID.get()
    now = time.time()

    thread = get_chat_thread(resolved_chat_id)
    if thread and thread.get("is_ephemeral"):
        _EPHEMERAL_MSG_ID_SEQ += 1
        msg_obj = {
            "id": _EPHEMERAL_MSG_ID_SEQ,
            "chat_id": resolved_chat_id,
            "role": role,
            "content": content,
            "metadata": meta_dict,
            "created_at": now,
        }
        if resolved_chat_id not in _EPHEMERAL_MESSAGES:
            _EPHEMERAL_MESSAGES[resolved_chat_id] = []
        _EPHEMERAL_MESSAGES[resolved_chat_id].append(msg_obj)
        conn = get_conn()
        conn.execute(
            "UPDATE chat_threads SET updated_at = ? WHERE chat_id = ?",
            (now, resolved_chat_id),
        )
        conn.commit()
        conn.close()
        return dict(msg_obj)

    conn = get_conn()
    cur = conn.cursor()
    meta_str = json.dumps(meta_dict)
    cur.execute(
        "INSERT INTO messages (chat_id, role, content, metadata, created_at) VALUES (?, ?, ?, ?, ?)",
        (resolved_chat_id, role, content, meta_str, now),
    )
    msg_id = cur.lastrowid
    cur.execute(
        "UPDATE chat_threads SET updated_at = ? WHERE chat_id = ?",
        (now, resolved_chat_id),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    conn.close()
    d = dict(row)
    d["chat_id"] = resolved_chat_id
    d["metadata"] = meta_dict
    return d


# ==================== IMAGE GALLERY ====================
GALLERY_FILENAME_RE = re.compile(r"^(?:jarvis|pixelbro)_gen_[A-Za-z0-9_\-]{1,80}\.png$")
GALLERY_URL_PREFIX = "/static/generated/"


def _image_id_from_url(url: str) -> str:
    name = (url or "").rsplit("/", 1)[-1]
    return name if GALLERY_FILENAME_RE.fullmatch(name) else ""


def _created_at_from_filename(name: str, fallback: float) -> float:
    m = re.match(r"^(?:jarvis|pixelbro)_gen_(\d{12,14})", name)
    return int(m.group(1)) / 1000.0 if m else fallback


def register_image(
    image_url: str,
    chat_id: str = "",
    profile_id: str = "",
    prompt: str = "",
    model_id: str = "",
    is_ephemeral: bool = False,
    created_at: Optional[float] = None,
) -> Optional[str]:
    """Upserts a gallery row. Upsert (not ignore) because a gallery listing may index the file a
    moment before the orchestrator registers it with its chat."""
    image_id = _image_id_from_url(image_url)
    if not image_id:
        return None
    ts = created_at or _created_at_from_filename(image_id, time.time())
    conn = get_conn()
    conn.execute(
        """
        INSERT INTO images (image_id, chat_id, profile_id, prompt, model_id, is_ephemeral, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(image_id) DO UPDATE SET
            chat_id = excluded.chat_id,
            profile_id = excluded.profile_id,
            prompt = excluded.prompt,
            model_id = excluded.model_id,
            is_ephemeral = excluded.is_ephemeral
        """,
        (image_id, chat_id or "", profile_id or "", (prompt or "")[:4000], model_id or "", 1 if is_ephemeral else 0, ts),
    )
    conn.commit()
    conn.close()
    return image_id


def sync_gallery_index(generated_dir: Path, include_messages: bool = False) -> None:
    """
    Keeps the `images` table in step with the files on disk.
    - include_messages: backfills chat/prompt info from stored chat messages (run once at startup).
    - Files on disk with no row are indexed as orphans (no chat -> visible to the Host only).
    - Rows whose file is gone are dropped.
    """
    conn = get_conn()
    known = {r["image_id"] for r in conn.execute("SELECT image_id FROM images").fetchall()}

    if include_messages:
        rows = conn.execute(
            "SELECT chat_id, metadata, created_at FROM messages WHERE metadata LIKE '%image_url%'"
        ).fetchall()
        for r in rows:
            try:
                meta = json.loads(r["metadata"] or "{}")
            except Exception:
                continue
            image_id = _image_id_from_url(meta.get("image_url", ""))
            if not image_id or image_id in known:
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO images (image_id, chat_id, profile_id, prompt, model_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    image_id,
                    r["chat_id"] or "chat-main",
                    meta.get("profile_id", ""),
                    (meta.get("translated_prompt") or "")[:4000],
                    meta.get("model_id", ""),
                    _created_at_from_filename(image_id, r["created_at"]),
                ),
            )
            known.add(image_id)

    on_disk = set()
    if generated_dir.is_dir():
        for p in generated_dir.iterdir():
            if GALLERY_FILENAME_RE.fullmatch(p.name):
                on_disk.add(p.name)
                if p.name not in known:
                    conn.execute(
                        "INSERT OR IGNORE INTO images (image_id, created_at) VALUES (?, ?)",
                        (p.name, _created_at_from_filename(p.name, p.stat().st_mtime)),
                    )
    missing = known - on_disk
    if missing:
        conn.executemany("DELETE FROM images WHERE image_id = ?", [(m,) for m in missing])
    conn.commit()
    conn.close()


def _format_image_row(row: Any) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["tags"] = json.loads(d.get("tags") or "[]")
    except Exception:
        d["tags"] = []
    d["url"] = GALLERY_URL_PREFIX + d["image_id"]
    return d


def get_gallery_image(image_id: str) -> Optional[Dict[str, Any]]:
    if not GALLERY_FILENAME_RE.fullmatch(image_id or ""):
        return None
    conn = get_conn()
    row = conn.execute("SELECT * FROM images WHERE image_id = ?", (image_id,)).fetchone()
    conn.close()
    return _format_image_row(row) if row else None


def can_view_gallery_image(image: Optional[Dict[str, Any]], profile_id: str, is_host: bool) -> bool:
    """
    Gallery visibility mirrors chat visibility:
    - Images from private (ephemeral) chats are never listed.
    - Images whose chat no longer exists (or legacy files with no chat) are Host-only.
    - Otherwise the viewer must be allowed to open the chat the image was made in.
    """
    if not image or image.get("is_ephemeral"):
        return False
    thread = get_chat_thread(image.get("chat_id") or "") if image.get("chat_id") else None
    if not thread or thread.get("is_archived"):
        return bool(is_host)
    if thread.get("is_ephemeral"):
        return False
    return can_access_chat_thread(thread, profile_id, is_host)


def list_gallery_images(profile_id: str, is_host: bool) -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM images WHERE is_ephemeral = 0 ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    threads = {t["chat_id"]: t for t in list_chat_threads(profile_id="usr-host", is_host=True)}
    profiles = {p["profile_id"]: p for p in list_user_profiles()}

    out: List[Dict[str, Any]] = []
    for r in rows:
        img = _format_image_row(r)
        thread = threads.get(img.get("chat_id") or "")
        if not thread:
            if not is_host:
                continue
        elif thread.get("is_ephemeral") or not can_access_chat_thread(thread, profile_id, is_host):
            continue
        prof = profiles.get(img.get("profile_id") or "")
        img["chat_title"] = thread["title"] if thread else ""
        img["chat_icon"] = thread.get("icon", "") if thread else ""
        img["chat_locked"] = bool(thread and thread.get("is_locked"))
        img["profile_name"] = prof["display_name"] if prof else ""
        out.append(img)
    return out


def save_image_analysis(image_id: str, description: str, tags: List[str], vision_model: str) -> None:
    clean_tags = [str(t).strip().lower()[:40] for t in (tags or []) if str(t).strip()][:12]
    conn = get_conn()
    conn.execute(
        "UPDATE images SET description = ?, tags = ?, vision_model = ?, analyzed_at = ? WHERE image_id = ?",
        ((description or "").strip()[:2000], json.dumps(clean_tags), vision_model, time.time(), image_id),
    )
    conn.commit()
    conn.close()


def get_image_description(image_url: str) -> str:
    image_id = _image_id_from_url(image_url)
    if not image_id:
        return ""
    conn = get_conn()
    row = conn.execute("SELECT description FROM images WHERE image_id = ?", (image_id,)).fetchone()
    conn.close()
    return (row["description"] or "") if row else ""


def purge_ephemeral_images(chat_id: Optional[str] = None) -> List[str]:
    """
    Deletes image files (and their rows) generated in private / ephemeral chats, so a RAM-only chat
    leaves nothing on disk once it ends. With `chat_id`, only that chat's images; otherwise every
    ephemeral image (used at startup, when all ephemeral chats are already gone).
    """
    conn = get_conn()
    if chat_id:
        rows = conn.execute(
            "SELECT image_id FROM images WHERE is_ephemeral = 1 AND chat_id = ?", (chat_id,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT image_id FROM images WHERE is_ephemeral = 1").fetchall()
    removed: List[str] = []
    for r in rows:
        image_id = r["image_id"]
        if not GALLERY_FILENAME_RE.fullmatch(image_id):
            continue
        try:
            (GENERATED_DIR / image_id).unlink(missing_ok=True)
        except OSError:
            continue
        conn.execute("DELETE FROM images WHERE image_id = ?", (image_id,))
        removed.append(image_id)
    conn.commit()
    conn.close()
    return removed


def _delete_media_record(table: str, id_col: str, media_id: str, url: str, key: str) -> List[str]:
    """
    Deletes a media row and blanks its link in every message that showed it (`{key}_url` -> "", plus
    `{key}_deleted`), so the chat renders a note instead of a broken player. Returns the chat ids touched.
    The caller deletes the file itself.
    """
    url_key, deleted_key = f"{key}_url", f"{key}_deleted"
    touched: List[str] = []
    conn = get_conn()
    conn.execute(f"DELETE FROM {table} WHERE {id_col} = ?", (media_id,))
    for r in conn.execute("SELECT id, chat_id, metadata FROM messages WHERE metadata LIKE ?", (f"%{media_id}%",)).fetchall():
        try:
            meta = json.loads(r["metadata"] or "{}")
        except Exception:
            continue
        if meta.get(url_key) != url:
            continue
        meta[url_key] = ""
        meta[deleted_key] = True
        conn.execute("UPDATE messages SET metadata = ? WHERE id = ?", (json.dumps(meta), r["id"]))
        touched.append(r["chat_id"] or "chat-main")
    conn.commit()
    conn.close()
    for cid, msgs in _EPHEMERAL_MESSAGES.items():
        for m in msgs:
            meta = m.get("metadata") or {}
            if meta.get(url_key) == url:
                meta[url_key] = ""
                meta[deleted_key] = True
                touched.append(cid)
    return sorted(set(touched))


def delete_gallery_image_record(image_id: str) -> List[str]:
    return _delete_media_record("images", "image_id", image_id, GALLERY_URL_PREFIX + image_id, "image")


# ==================== MESSAGE EDITING & FEEDBACK ====================
def get_message(message_id: int, chat_id: str) -> Optional[Dict[str, Any]]:
    """Looks up one message in a chat (persistent or ephemeral)."""
    thread = get_chat_thread(chat_id)
    if thread and thread.get("is_ephemeral"):
        for m in _EPHEMERAL_MESSAGES.get(chat_id, []):
            if m["id"] == message_id:
                return dict(m, metadata=dict(m.get("metadata") or {}))
        return None
    conn = get_conn()
    row = conn.execute("SELECT * FROM messages WHERE id = ? AND chat_id = ?", (message_id, chat_id)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    try:
        d["metadata"] = json.loads(d.get("metadata") or "{}")
    except Exception:
        d["metadata"] = {}
    return d


def get_latest_user_message(chat_id: str) -> Optional[Dict[str, Any]]:
    msgs = [m for m in list_messages(limit=200, chat_id=chat_id) if m.get("role") == "user"]
    return msgs[-1] if msgs else None


def delete_messages_from(chat_id: str, message_id: int) -> int:
    """Deletes `message_id` and every later message in the chat (used by edit-and-resend)."""
    thread = get_chat_thread(chat_id)
    if thread and thread.get("is_ephemeral"):
        before = _EPHEMERAL_MESSAGES.get(chat_id, [])
        _EPHEMERAL_MESSAGES[chat_id] = [m for m in before if m["id"] < message_id]
        return len(before) - len(_EPHEMERAL_MESSAGES[chat_id])
    conn = get_conn()
    cur = conn.execute("DELETE FROM messages WHERE chat_id = ? AND id >= ?", (chat_id, message_id))
    conn.commit()
    conn.close()
    return cur.rowcount


def set_message_feedback(message_id: int, chat_id: str, profile_id: str, rating: int, comment: str = "") -> None:
    """rating: 1 (good), -1 (bad) or 0 (remove rating)."""
    conn = get_conn()
    if rating == 0:
        conn.execute("DELETE FROM message_feedback WHERE message_id = ? AND profile_id = ?", (message_id, profile_id))
        conn.commit()
        conn.close()
        return
    msg = conn.execute("SELECT * FROM messages WHERE id = ? AND chat_id = ?", (message_id, chat_id)).fetchone()
    if not msg:
        conn.close()
        return
    prev_user = conn.execute(
        "SELECT content FROM messages WHERE chat_id = ? AND id < ? AND role = 'user' ORDER BY id DESC LIMIT 1",
        (chat_id, message_id),
    ).fetchone()
    try:
        meta = json.loads(msg["metadata"] or "{}")
    except Exception:
        meta = {}
    now = time.time()
    conn.execute(
        """
        INSERT INTO message_feedback (message_id, chat_id, profile_id, rating, comment, prompt_text, response_text, model_id, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(message_id, profile_id) DO UPDATE SET
            rating = excluded.rating, comment = excluded.comment, updated_at = excluded.updated_at
        """,
        (
            message_id,
            chat_id,
            profile_id,
            1 if rating > 0 else -1,
            (comment or "").strip()[:500],
            (prev_user["content"] if prev_user else "")[:4000],
            (msg["content"] or "")[:6000],
            meta.get("model_id", ""),
            now,
            now,
        ),
    )
    conn.commit()
    conn.close()


def get_feedback_for_messages(message_ids: List[int], profile_id: str) -> Dict[int, Dict[str, Any]]:
    if not message_ids:
        return {}
    conn = get_conn()
    marks = ",".join("?" * len(message_ids))
    rows = conn.execute(
        f"SELECT message_id, rating, comment FROM message_feedback WHERE profile_id = ? AND message_id IN ({marks})",
        (profile_id, *message_ids),
    ).fetchall()
    conn.close()
    return {r["message_id"]: {"rating": r["rating"], "comment": r["comment"] or ""} for r in rows}


def list_feedback(limit: Optional[int] = None) -> List[Dict[str, Any]]:
    conn = get_conn()
    sql = "SELECT * FROM message_feedback ORDER BY updated_at DESC"
    rows = conn.execute(sql + (" LIMIT ?" if limit else ""), ((limit,) if limit else ())).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_learned_preferences() -> Dict[str, Any]:
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = 'learned_preferences'").fetchone()
    conn.close()
    base = {"guide": "", "updated_at": 0, "based_on": 0, "ratings_at_update": 0}
    if row:
        try:
            base.update(json.loads(row["value"]))
        except Exception:
            pass
    return base


def save_learned_preferences(guide: str, based_on: int, ratings_at_update: Optional[int] = None) -> Dict[str, Any]:
    data = {
        "guide": (guide or "").strip()[:3000],
        "updated_at": time.time(),
        "based_on": int(based_on),
        "ratings_at_update": int(ratings_at_update if ratings_at_update is not None else based_on),
    }
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('learned_preferences', ?)", (json.dumps(data),)
    )
    conn.commit()
    conn.close()
    return data


def count_feedback_since(ts: float) -> int:
    conn = get_conn()
    row = conn.execute("SELECT COUNT(*) AS c FROM message_feedback WHERE updated_at > ?", (ts,)).fetchone()
    conn.close()
    return int(row["c"])


def feedback_stats() -> Dict[str, int]:
    conn = get_conn()
    row = conn.execute(
        "SELECT COUNT(*) AS total, COALESCE(SUM(rating > 0), 0) AS up, COALESCE(SUM(rating < 0), 0) AS down FROM message_feedback"
    ).fetchone()
    conn.close()
    return {"total": int(row["total"]), "up": int(row["up"]), "down": int(row["down"])}


# ==================== MUSIC TRACKS ====================
TRACK_FILENAME_RE = re.compile(r"^(?:jarvis|pixelbro)_song_[A-Za-z0-9_\-]{1,80}\.(m4a|mp3)$")
TRACK_URL_PREFIX = "/static/generated_audio/"


def register_track(
    track_id: str, chat_id: str, profile_id: str, title: str, caption: str, lyrics: str,
    duration_sec: float, model_id: str, is_ephemeral: bool,
) -> Optional[str]:
    if not TRACK_FILENAME_RE.fullmatch(track_id or ""):
        return None
    conn = get_conn()
    conn.execute(
        """
        INSERT OR REPLACE INTO tracks (track_id, chat_id, profile_id, title, caption, lyrics, duration_sec, model_id, is_ephemeral, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (track_id, chat_id or "", profile_id or "", (title or "")[:120], (caption or "")[:1000], (lyrics or "")[:8000],
         float(duration_sec or 0), model_id or "", 1 if is_ephemeral else 0, time.time()),
    )
    conn.commit()
    conn.close()
    return track_id


def _format_track_row(row: Any) -> Dict[str, Any]:
    d = dict(row)
    d["url"] = TRACK_URL_PREFIX + d["track_id"]
    return d


def get_track(track_id: str) -> Optional[Dict[str, Any]]:
    if not TRACK_FILENAME_RE.fullmatch(track_id or ""):
        return None
    conn = get_conn()
    row = conn.execute("SELECT * FROM tracks WHERE track_id = ?", (track_id,)).fetchone()
    conn.close()
    return _format_track_row(row) if row else None


def can_view_track(track: Optional[Dict[str, Any]], profile_id: str, is_host: bool) -> bool:
    """Same rules as gallery images: private chats never, deleted/archived chats Host-only."""
    return can_view_gallery_image(track, profile_id, is_host)


def list_tracks(profile_id: str, is_host: bool) -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM tracks WHERE is_ephemeral = 0 ORDER BY created_at DESC").fetchall()
    conn.close()
    threads = {t["chat_id"]: t for t in list_chat_threads(profile_id="usr-host", is_host=True)}
    profiles = {p["profile_id"]: p for p in list_user_profiles()}
    out: List[Dict[str, Any]] = []
    for r in rows:
        t = _format_track_row(r)
        thread = threads.get(t.get("chat_id") or "")
        if not thread:
            if not is_host:
                continue
        elif thread.get("is_ephemeral") or not can_access_chat_thread(thread, profile_id, is_host):
            continue
        prof = profiles.get(t.get("profile_id") or "")
        t["chat_title"] = thread["title"] if thread else ""
        t["chat_icon"] = thread.get("icon", "") if thread else ""
        t["profile_name"] = prof["display_name"] if prof else ""
        out.append(t)
    return out


def delete_track_record(track_id: str) -> List[str]:
    return _delete_media_record("tracks", "track_id", track_id, TRACK_URL_PREFIX + track_id, "audio")


def purge_ephemeral_tracks(chat_id: Optional[str] = None) -> List[str]:
    """Like purge_ephemeral_images: songs from a private chat leave nothing on disk once it ends."""
    conn = get_conn()
    q = "SELECT track_id FROM tracks WHERE is_ephemeral = 1" + (" AND chat_id = ?" if chat_id else "")
    rows = conn.execute(q, (chat_id,) if chat_id else ()).fetchall()
    removed: List[str] = []
    for r in rows:
        tid = r["track_id"]
        if not TRACK_FILENAME_RE.fullmatch(tid):
            continue
        try:
            (GENERATED_AUDIO_DIR / tid).unlink(missing_ok=True)
        except OSError:
            continue
        conn.execute("DELETE FROM tracks WHERE track_id = ?", (tid,))
        removed.append(tid)
    conn.commit()
    conn.close()
    return removed


def get_track_summary(audio_url: str) -> str:
    name = (audio_url or "").rsplit("/", 1)[-1]
    t = get_track(name)
    return f"'{t['title']}' ({t['caption'][:160]})" if t else ""


# ==================== GENERATED VIDEOS ====================
VIDEO_FILENAME_RE = re.compile(r"^pixelbro_vid_[A-Za-z0-9_\-]{1,80}\.mp4$")
VIDEO_URL_PREFIX = "/static/generated_video/"


def register_video(
    video_id: str, chat_id: str, profile_id: str, title: str, prompt: str,
    duration_sec: float, model_id: str, is_ephemeral: bool,
) -> Optional[str]:
    if not VIDEO_FILENAME_RE.fullmatch(video_id or ""):
        return None
    conn = get_conn()
    conn.execute(
        """
        INSERT OR REPLACE INTO videos (video_id, chat_id, profile_id, title, prompt, duration_sec, model_id, is_ephemeral, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (video_id, chat_id or "", profile_id or "", (title or "")[:120], (prompt or "")[:2000],
         float(duration_sec or 0), model_id or "", 1 if is_ephemeral else 0, time.time()),
    )
    conn.commit()
    conn.close()
    return video_id


def _format_video_row(row: Any) -> Dict[str, Any]:
    d = dict(row)
    d["url"] = VIDEO_URL_PREFIX + d["video_id"]
    return d


def get_video(video_id: str) -> Optional[Dict[str, Any]]:
    if not VIDEO_FILENAME_RE.fullmatch(video_id or ""):
        return None
    conn = get_conn()
    row = conn.execute("SELECT * FROM videos WHERE video_id = ?", (video_id,)).fetchone()
    conn.close()
    return _format_video_row(row) if row else None


def can_view_video(video: Optional[Dict[str, Any]], profile_id: str, is_host: bool) -> bool:
    """Same rules as gallery images and songs: private chats never, deleted/archived chats Host-only."""
    return can_view_gallery_image(video, profile_id, is_host)


def list_videos(profile_id: str, is_host: bool) -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM videos WHERE is_ephemeral = 0 ORDER BY created_at DESC").fetchall()
    conn.close()
    threads = {t["chat_id"]: t for t in list_chat_threads(profile_id="usr-host", is_host=True)}
    profiles = {p["profile_id"]: p for p in list_user_profiles()}
    out: List[Dict[str, Any]] = []
    for r in rows:
        v = _format_video_row(r)
        thread = threads.get(v.get("chat_id") or "")
        if not thread:
            if not is_host:
                continue
        elif thread.get("is_ephemeral") or not can_access_chat_thread(thread, profile_id, is_host):
            continue
        prof = profiles.get(v.get("profile_id") or "")
        v["chat_title"] = thread["title"] if thread else ""
        v["chat_icon"] = thread.get("icon", "") if thread else ""
        v["profile_name"] = prof["display_name"] if prof else ""
        out.append(v)
    return out


def delete_video_record(video_id: str) -> List[str]:
    return _delete_media_record("videos", "video_id", video_id, VIDEO_URL_PREFIX + video_id, "video")


def purge_ephemeral_videos(chat_id: Optional[str] = None) -> List[str]:
    """Like purge_ephemeral_tracks: videos from a private chat leave nothing on disk once it ends."""
    conn = get_conn()
    q = "SELECT video_id FROM videos WHERE is_ephemeral = 1" + (" AND chat_id = ?" if chat_id else "")
    rows = conn.execute(q, (chat_id,) if chat_id else ()).fetchall()
    removed: List[str] = []
    for r in rows:
        vid = r["video_id"]
        if not VIDEO_FILENAME_RE.fullmatch(vid):
            continue
        try:
            (GENERATED_VIDEO_DIR / vid).unlink(missing_ok=True)
            (GENERATED_VIDEO_DIR / re.sub(r"\.mp4$", ".jpg", vid)).unlink(missing_ok=True)
        except OSError:
            continue
        conn.execute("DELETE FROM videos WHERE video_id = ?", (vid,))
        removed.append(vid)
    conn.commit()
    conn.close()
    return removed


def get_video_summary(video_url: str) -> str:
    name = (video_url or "").rsplit("/", 1)[-1]
    v = get_video(name)
    return f"'{v['title']}' ({v['prompt'][:160]})" if v else ""


# ==================== GUEST PAIRING CODES ====================
GUEST_CODE_COUNT = 5
# Pairing codes (rotating and guest) are 8 case-sensitive characters from 0-9, A-Z, a-z: 62^8 ≈ 2.2e14 combinations.
PAIRING_CODE_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
PAIRING_CODE_LENGTH = 8
_PAIRING_CODE_RE = re.compile(rf"[0-9A-Za-z]{{{PAIRING_CODE_LENGTH}}}")
# scrypt (memory-hard): ~33 ms and 16 MB per hash on the M1 Pro, so a leaked hash can't be brute-forced
# within a code's lifetime, while a pairing attempt (at most 7 hashes) stays well under a second.
_SCRYPT_PARAMS = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def normalize_pairing_code(submitted: str) -> Optional[str]:
    """Strips spaces/dashes; returns the code only if it is exactly 8 ASCII letters/digits (case kept)."""
    cleaned = re.sub(r"[\s-]+", "", submitted or "")
    return cleaned if _PAIRING_CODE_RE.fullmatch(cleaned) else None


def random_pairing_code() -> str:
    """8 characters drawn with the OS CSPRNG (secrets -> /dev/urandom / getentropy)."""
    while True:
        code = "".join(secrets.choice(PAIRING_CODE_ALPHABET) for _ in range(PAIRING_CODE_LENGTH))
        if not code.isdigit():  # always visibly alphanumeric
            return code


def hash_pairing_code(code: str, salt: bytes) -> bytes:
    return hashlib.scrypt(code.encode("ascii"), salt=salt, **_SCRYPT_PARAMS)


def new_pairing_code_hash(code: str) -> tuple:
    salt = secrets.token_bytes(16)
    return salt, hash_pairing_code(code, salt)


def format_pairing_code(code: str) -> str:
    return f"{code[:4]} {code[4:]}"


def _migrate_plaintext_guest_codes(conn: sqlite3.Connection) -> None:
    """Older databases stored guest codes in a plaintext `code` column: hash them and drop the column."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(guest_codes)").fetchall()}
    if "code" not in cols:
        return
    rows = conn.execute("SELECT * FROM guest_codes ORDER BY id").fetchall()
    conn.execute("PRAGMA secure_delete = ON")  # zero freed pages instead of leaving the old rows in them
    conn.execute("ALTER TABLE guest_codes RENAME TO guest_codes_plaintext_old")
    conn.execute(
        """
        CREATE TABLE guest_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label INTEGER NOT NULL DEFAULT 0,
            code_salt BLOB NOT NULL,
            code_hash BLOB NOT NULL,
            created_at REAL NOT NULL,
            used_at REAL DEFAULT 0,
            used_by TEXT DEFAULT '',
            used_device_id TEXT DEFAULT ''
        )
        """
    )
    for i, r in enumerate(rows, 1):
        salt, digest = new_pairing_code_hash(r["code"])
        conn.execute(
            "INSERT INTO guest_codes (id, label, code_salt, code_hash, created_at, used_at, used_by, used_device_id) VALUES (?,?,?,?,?,?,?,?)",
            (r["id"], i, salt, digest, r["created_at"], r["used_at"] or 0, r["used_by"] or "", r["used_device_id"] or ""),
        )
    conn.execute("DROP TABLE guest_codes_plaintext_old")
    conn.commit()
    # Rebuild the file, then fold and truncate the WAL journal, so no copy of the old codes is left on disk
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.execute("PRAGMA secure_delete = OFF")


def list_guest_codes() -> List[Dict[str, Any]]:
    """Status of each guest code. The codes themselves are never readable again after they are issued."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, label, created_at, used_at, used_by, used_device_id FROM guest_codes ORDER BY label, id"
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["used"] = bool(d.get("used_at"))
        out.append(d)
    return out


def regenerate_guest_codes() -> List[Dict[str, Any]]:
    """
    Replaces the whole set with GUEST_CODE_COUNT fresh codes; any unused old code stops working.
    Only the salted hashes are stored. The plaintext codes are in this return value and nowhere else,
    so the caller must hand them to the Host now.
    """
    codes: List[str] = []
    while len(codes) < GUEST_CODE_COUNT:
        c = random_pairing_code()
        if c not in codes:
            codes.append(c)
    now = time.time()
    hashed = [(i, *new_pairing_code_hash(c)) for i, c in enumerate(codes, 1)]
    conn = get_conn()
    conn.execute("DELETE FROM guest_codes")
    conn.executemany(
        "INSERT INTO guest_codes (label, code_salt, code_hash, created_at) VALUES (?, ?, ?, ?)",
        [(label, salt, digest, now) for label, salt, digest in hashed],
    )
    conn.commit()
    conn.close()
    plain = dict(zip(range(1, len(codes) + 1), codes))
    out = list_guest_codes()
    for d in out:
        d["code"] = plain[d["label"]]
        d["formatted_code"] = format_pairing_code(d["code"])
    return out


def ensure_guest_codes() -> None:
    conn = get_conn()
    _migrate_plaintext_guest_codes(conn)
    n = conn.execute("SELECT COUNT(*) AS c FROM guest_codes").fetchone()["c"]
    conn.close()
    if n == 0:
        regenerate_guest_codes()


def consume_guest_code(submitted: str, used_by: str) -> Optional[int]:
    """
    Marks a matching unused guest code as used and returns its id (None if no match). Every unused code's
    salted hash is computed and compared in constant time; the UPDATE only succeeds while the code is
    still unused, so a code can never be redeemed twice.
    """
    cleaned = normalize_pairing_code(submitted)
    if cleaned is None:
        return None
    conn = get_conn()
    try:
        match_id = None
        for r in conn.execute("SELECT id, code_salt, code_hash FROM guest_codes WHERE used_at = 0").fetchall():
            if hmac.compare_digest(hash_pairing_code(cleaned, r["code_salt"]), r["code_hash"]):
                match_id = r["id"]
        if match_id is None:
            return None
        cur = conn.execute(
            "UPDATE guest_codes SET used_at = ?, used_by = ? WHERE id = ? AND used_at = 0",
            (time.time(), (used_by or "")[:80], match_id),
        )
        conn.commit()
        return match_id if cur.rowcount == 1 else None
    finally:
        conn.close()


def set_guest_code_device(code_id: int, device_id: str) -> None:
    conn = get_conn()
    conn.execute("UPDATE guest_codes SET used_device_id = ? WHERE id = ?", (device_id, code_id))
    conn.commit()
    conn.close()


def clear_messages(chat_id: Optional[str] = None) -> None:
    if chat_id and chat_id in _EPHEMERAL_MESSAGES:
        _EPHEMERAL_MESSAGES[chat_id] = []
        purge_ephemeral_images(chat_id)
        purge_ephemeral_tracks(chat_id)
        purge_ephemeral_videos(chat_id)
    elif not chat_id:
        _EPHEMERAL_MESSAGES.clear()
    conn = get_conn()
    if chat_id:
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
    else:
        conn.execute("DELETE FROM messages")
    conn.commit()
    conn.close()


# ==================== SANITY LOGS ====================
def add_sanity_log(
    slot: str, model_id: str, status: str, raw_error: str = "", ai_explanation: str = "", device: str = ""
) -> Dict[str, Any]:
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    cur.execute(
        "INSERT INTO sanity_logs (slot, model_id, status, raw_error, ai_explanation, created_at, device) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (slot, model_id, status, raw_error, ai_explanation, now, device),
    )
    log_id = cur.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM sanity_logs WHERE id = ?", (log_id,)).fetchone()
    conn.close()
    return dict(row)


def list_sanity_logs(limit: int = 20, device: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_conn()
    if device is None:
        rows = conn.execute("SELECT * FROM sanity_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM sanity_logs WHERE device = ? ORDER BY id DESC LIMIT ?", (device, limit)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ==================== SECURITY GATE COOLDOWN & AUDIT LOGS ====================
INITIAL_GATE_ATTEMPTS_LIMIT = 5
# Increasing cooldown tiers up to 5 minutes (300s):
# Tier 1 (at 10th failed attempt): 30s
# Tier 2 (at 11th failed attempt, +1 after Tier 1): 60s (1m)
# Tier 3 (at 12th failed attempt, +1 after Tier 2): 120s (2m)
# Tier 4 (at 13th failed attempt, +1 after Tier 3): 180s (3m)
# Tier 5+ (at 14th+ failed attempt, +1 after Tier 4): 300s (5m max)
# Escalation is steep and never revealed to unpaired visitors: 30s, 2m, 5m, 15m, 1h, 6h, then 24h per attempt.
# At the 24h cap an attacker gets ~365 guesses a year against a code that changes every minute.
GATE_COOLDOWN_TIERS_SEC = [30, 120, 300, 900, 3600, 21600, 86400]


_CACHED_GATE_SEAL_SECRET: Optional[bytes] = None

def get_gate_seal_secret() -> bytes:
    global _CACHED_GATE_SEAL_SECRET
    if _CACHED_GATE_SEAL_SECRET is not None:
        return _CACHED_GATE_SEAL_SECRET
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = 'gate_seal_secret'").fetchone()
    if row and row["value"]:
        conn.close()
        _CACHED_GATE_SEAL_SECRET = row["value"].encode("utf-8")
        return _CACHED_GATE_SEAL_SECRET
    sec = secrets.token_hex(32)
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('gate_seal_secret', ?)", (sec,))
    conn.commit()
    conn.close()
    _CACHED_GATE_SEAL_SECRET = sec.encode("utf-8")
    return _CACHED_GATE_SEAL_SECRET


def _tier_and_cooldown_for_attempts(failed_attempts: int) -> tuple[int, int]:
    """
    Returns (tier_number, cooldown_seconds) for a given total failed_attempts count.
    - < 10 failed attempts -> (0, 0)
    - 10 failed attempts -> Tier 1 (30s)
    - 11 failed attempts (+1 more) -> Tier 2 (60s)
    - 12 failed attempts (+1 more) -> Tier 3 (120s)
    - 13 failed attempts (+1 more) -> Tier 4 (180s)
    - 14+ failed attempts (+1 more) -> Tier 5 (300s / 5 minutes max)
    """
    if failed_attempts < INITIAL_GATE_ATTEMPTS_LIMIT:
        return 0, 0
    tier_idx = min(
        failed_attempts - INITIAL_GATE_ATTEMPTS_LIMIT,
        len(GATE_COOLDOWN_TIERS_SEC) - 1,
    )
    return tier_idx + 1, GATE_COOLDOWN_TIERS_SEC[tier_idx]


def _format_duration_label(seconds: int) -> str:
    if seconds >= 60:
        mins = seconds // 60
        rem = seconds % 60
        return f"{mins}m {rem:02d}s" if rem else f"{mins} minute{'s' if mins != 1 else ''}"
    return f"{seconds} seconds"


def _build_gate_status_dict(row: Dict[str, Any]) -> Dict[str, Any]:
    now = time.time()
    failed = int(row.get("failed_attempts") or 0)
    locked_until = float(row.get("locked_until") or 0.0)
    current_cd_sec = int(row.get("current_cooldown_sec") or 0)
    tier = int(row.get("cooldown_tier") or 0)

    remaining_cd = max(0, int(round(locked_until - now)))
    is_locked = remaining_cd > 0

    if is_locked:
        attempts_left = 0
    elif failed < INITIAL_GATE_ATTEMPTS_LIMIT:
        attempts_left = INITIAL_GATE_ATTEMPTS_LIMIT - failed
    else:
        # After the first 10 failed attempts and cooldown expiry, exactly 1 more failed attempt triggers the next tier!
        attempts_left = 1

    next_attempt_num = failed + 1 if failed >= INITIAL_GATE_ATTEMPTS_LIMIT else INITIAL_GATE_ATTEMPTS_LIMIT
    next_tier, next_cd_sec = _tier_and_cooldown_for_attempts(next_attempt_num)

    if is_locked:
        warning_text = (
            f"SECURITY GATE LOCKED (Tier {tier} Cooldown): Wait {remaining_cd}s before retrying. "
            f"After cooldown expires, 1 more failed attempt will trigger Tier {next_tier} Cooldown ({_format_duration_label(next_cd_sec)})."
        )
    elif failed == 0:
        warning_text = (
            f"Security Gate Armed: {attempts_left} attempts remaining before Tier 1 Cooldown (30s)."
        )
    elif failed < INITIAL_GATE_ATTEMPTS_LIMIT:
        warning_text = (
            f"WARNING: {attempts_left} attempt{'s' if attempts_left != 1 else ''} remaining before "
            f"Security Gate Cooldown (Tier 1: 30s). [{failed}/{INITIAL_GATE_ATTEMPTS_LIMIT} failed]"
        )
    else:
        warning_text = (
            f"CRITICAL WARNING: {attempts_left} attempt remaining! "
            f"1 more failed attempt immediately starts Tier {next_tier} Cooldown ({_format_duration_label(next_cd_sec)})."
        )

    return {
        "failed_attempts": failed,
        "max_initial_attempts": INITIAL_GATE_ATTEMPTS_LIMIT,
        "attempts_remaining": attempts_left,
        "is_locked": is_locked,
        "cooldown_remaining_sec": remaining_cd,
        "current_cooldown_duration_sec": current_cd_sec,
        "cooldown_tier": tier,
        "next_cooldown_tier": next_tier,
        "next_cooldown_duration_sec": next_cd_sec,
        "next_cooldown_label": _format_duration_label(next_cd_sec),
        "locked_until": locked_until,
        "last_failed_at": float(row.get("last_failed_at") or 0.0),
        "warning_message": warning_text,
    }


def public_gate_status(status: Dict[str, Any]) -> Dict[str, Any]:
    """What an unpaired visitor may learn about the gate: only whether pairing is currently open."""
    return {"is_locked": bool(status.get("is_locked"))}


# The shared (all-visitor) gate is a backstop against guessing spread over many addresses. It locks only after
# many failures and never for long, so a stranger on the internet can't keep pairing shut for everyone. The full,
# steep escalation (up to 24 hours) applies to the guessing client itself: its address and its browser seal.
GLOBAL_GATE_ATTEMPTS_LIMIT = 30
GLOBAL_GATE_COOLDOWN_TIERS_SEC = [60, 300, 900]


def _global_tier_and_cooldown(failed_attempts: int) -> tuple[int, int]:
    if failed_attempts < GLOBAL_GATE_ATTEMPTS_LIMIT:
        return 0, 0
    idx = min(failed_attempts - GLOBAL_GATE_ATTEMPTS_LIMIT, len(GLOBAL_GATE_COOLDOWN_TIERS_SEC) - 1)
    return idx + 1, GLOBAL_GATE_COOLDOWN_TIERS_SEC[idx]


def _gate_rows(seal_id: Optional[str], client_ip: Optional[str]) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """(the shared row, the stricter of this client's address and seal rows)"""
    keys = ["global_gate"] + ([f"seal:{seal_id}"] if seal_id else []) + ([f"ip:{client_ip}"] if client_ip else [])
    conn = get_conn()
    rows = {
        r["scope_key"]: dict(r)
        for r in conn.execute(
            f"SELECT * FROM security_gate_state WHERE scope_key IN ({','.join('?' * len(keys))})", keys
        ).fetchall()
    }
    conn.close()
    empty = {"failed_attempts": 0, "locked_until": 0}
    shared = rows.get("global_gate") or dict(empty)
    client = dict(empty)
    for k in keys[1:]:
        r = rows.get(k)
        if r and (float(r.get("locked_until") or 0) > float(client.get("locked_until") or 0)
                  or int(r.get("failed_attempts") or 0) > int(client.get("failed_attempts") or 0)):
            client = r
    return shared, client


def get_security_gate_status(seal_id: Optional[str] = None, client_ip: Optional[str] = None) -> Dict[str, Any]:
    """
    The Security Gate as one client sees it: locked when its own address or browser seal is in a cooldown, or
    while the shared backstop is. Without a seal or address (the Host's view) it shows the shared gate.
    """
    shared, client = _gate_rows(seal_id, client_ip)
    now = time.time()
    if not (seal_id or client_ip):
        return _build_gate_status_dict(shared)
    shared_locked = float(shared.get("locked_until") or 0) > now
    client_locked = float(client.get("locked_until") or 0) > now
    if shared_locked and (not client_locked or float(shared["locked_until"]) > float(client["locked_until"])):
        return _build_gate_status_dict(shared)
    return _build_gate_status_dict(client)


def record_security_gate_failure(
    seal_id: Optional[str], client_ip: str, user_agent: str
) -> Dict[str, Any]:
    """Thread-safe wrapper: the status check + increment must be one atomic step."""
    with _GATE_LOCK:
        return _record_security_gate_failure_unlocked(seal_id, client_ip, user_agent)


def _write_gate_row(conn: Any, scope: str, failed: int, tier: int, cd_sec: int, now: float, client_ip: str, user_agent: str) -> None:
    conn.execute(
        """
        INSERT INTO security_gate_state (
            scope_key, failed_attempts, cooldown_tier, current_cooldown_sec, locked_until, last_failed_at, last_ip, last_ua
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(scope_key) DO UPDATE SET
            failed_attempts = excluded.failed_attempts,
            cooldown_tier = excluded.cooldown_tier,
            current_cooldown_sec = excluded.current_cooldown_sec,
            locked_until = excluded.locked_until,
            last_failed_at = excluded.last_failed_at,
            last_ip = excluded.last_ip,
            last_ua = excluded.last_ua
        """,
        (scope, failed, tier, cd_sec, (now + cd_sec) if cd_sec > 0 else 0.0, now, client_ip, (user_agent or "")[:200]),
    )


def _record_security_gate_failure_unlocked(
    seal_id: Optional[str], client_ip: str, user_agent: str
) -> Dict[str, Any]:
    """
    Counts one failed pairing attempt.
    - During an active cooldown nothing is counted and the timer can't be reset.
    - The client (its address and browser seal) escalates steeply: 5 free attempts, then 30s, 2m, 5m, 15m, 1h, 6h, 24h.
    - The shared backstop escalates gently and briefly (see GLOBAL_GATE_*), so one stranger can't lock out everyone.
    """
    current_status = get_security_gate_status(seal_id, client_ip)
    if current_status["is_locked"]:
        add_security_audit_log(
            event_type="GATE_BLOCKED_DURING_COOLDOWN",
            client_ip=client_ip,
            user_agent=user_agent,
            detail=(
                f"Rejected pairing attempt during active Tier {current_status['cooldown_tier']} "
                f"cooldown ({current_status['cooldown_remaining_sec']}s remaining)."
            ),
        )
        return current_status

    now = time.time()
    shared, client = _gate_rows(seal_id, client_ip)
    new_failed = int(client.get("failed_attempts") or 0) + 1
    tier, cd_sec = _tier_and_cooldown_for_attempts(new_failed)
    g_failed = int(shared.get("failed_attempts") or 0) + 1
    g_tier, g_cd = _global_tier_and_cooldown(g_failed)

    conn = get_conn()
    for sc in ([f"seal:{seal_id}"] if seal_id else []) + ([f"ip:{client_ip}"] if client_ip else []):
        _write_gate_row(conn, sc, new_failed, tier, cd_sec, now, client_ip, user_agent)
    _write_gate_row(conn, "global_gate", g_failed, g_tier, g_cd, now, client_ip, user_agent)
    conn.commit()
    conn.close()

    updated = get_security_gate_status(seal_id, client_ip)
    if g_cd:
        add_security_audit_log(
            event_type=f"GATE_SHARED_COOLDOWN_TIER_{g_tier}_TRIGGERED",
            client_ip=client_ip,
            user_agent=user_agent,
            detail=f"{g_failed} failed attempts from all visitors: pairing paused for everyone for {_format_duration_label(g_cd)}.",
        )
    if cd_sec:
        add_security_audit_log(
            event_type=f"GATE_COOLDOWN_TIER_{tier}_TRIGGERED",
            client_ip=client_ip,
            user_agent=user_agent,
            detail=(
                f"Failed attempt #{new_failed} from this address triggered Tier {tier} Cooldown "
                f"({cd_sec}s / {_format_duration_label(cd_sec)})."
            ),
        )
    elif not g_cd:
        add_security_audit_log(
            event_type="GATE_FAILED_ATTEMPT",
            client_ip=client_ip,
            user_agent=user_agent,
            detail=(
                f"Invalid verification code (failed attempt {new_failed}/{INITIAL_GATE_ATTEMPTS_LIMIT} from this address; "
                f"{updated['attempts_remaining']} attempts remaining before Tier 1 Cooldown)."
            ),
        )
    return updated


def reset_security_gate_state(seal_id: Optional[str] = None, reason: str = "Reset", client_ip: Optional[str] = None) -> Dict[str, Any]:
    """With a client (a successful pairing): clears that client's address and seal plus the shared backstop, never
    other clients' lockouts. Without one (the Host's manual reset): clears everything."""
    conn = get_conn()
    sql = "UPDATE security_gate_state SET failed_attempts = 0, cooldown_tier = 0, current_cooldown_sec = 0, locked_until = 0"
    if seal_id or client_ip:
        keys = ["global_gate"] + ([f"seal:{seal_id}"] if seal_id else []) + ([f"ip:{client_ip}"] if client_ip else [])
        conn.execute(f"{sql} WHERE scope_key IN ({','.join('?' * len(keys))})", keys)
    else:
        conn.execute(sql)
    conn.commit()
    conn.close()
    add_security_audit_log(
        event_type="GATE_STATE_RESET",
        client_ip="Host/Authorized",
        user_agent="",
        detail=reason,
    )
    return get_security_gate_status(seal_id, client_ip)


_audit_listener: Optional[Callable[[], None]] = None


def set_audit_listener(cb: Optional[Callable[[], None]]) -> None:
    """Called (from any thread) whenever the security audit log changes, so open screens update live."""
    global _audit_listener
    _audit_listener = cb


def _audit_changed() -> None:
    if _audit_listener:
        try:
            _audit_listener()
        except Exception:
            pass


def clear_security_audit_logs() -> int:
    conn = get_conn()
    n = conn.execute("DELETE FROM security_audit_logs").rowcount
    conn.commit()
    conn.close()
    _audit_changed()
    return n


def add_security_audit_log(
    event_type: str, client_ip: str = "", user_agent: str = "", detail: str = ""
) -> Dict[str, Any]:
    now = time.time()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO security_audit_logs (event_type, client_ip, user_agent, detail, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (event_type, client_ip[:80], (user_agent or "")[:200], detail[:500], now),
    )
    row_id = cur.lastrowid
    # Keep audit table bounded to most recent 500 entries
    cur.execute(
        "DELETE FROM security_audit_logs WHERE id NOT IN (SELECT id FROM security_audit_logs ORDER BY id DESC LIMIT 500)"
    )
    conn.commit()
    row = conn.execute("SELECT * FROM security_audit_logs WHERE id = ?", (row_id,)).fetchone()
    conn.close()
    _audit_changed()
    return dict(row) if row else {}


def list_security_audit_logs(limit: int = 35, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_conn()
    if event_type:
        rows = conn.execute(
            "SELECT * FROM security_audit_logs WHERE event_type = ? ORDER BY id DESC LIMIT ?", (event_type, limit)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM security_audit_logs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def list_security_event_types() -> List[Dict[str, Any]]:
    """Every event type in the log with how many times it happened, most frequent first (for the log filter)."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT event_type, COUNT(*) AS count FROM security_audit_logs GROUP BY event_type ORDER BY count DESC, event_type"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]
