#!/usr/bin/env python3
"""Pre-commit / pre-push / publish security scanner for PixelBro.

Fails (exit code 1) if ANY database, secret, private key, certificate, backup, user data folder,
generated media, compiled mobile release binary, or hardcoded server/tailnet IP is present in
tracked, staged, or would-be-tracked git files (or a clean export directory).

Usage:
    python3 scripts/check_no_secrets.py [--worktree | --git | --staged] [path]
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Tuple

FORBIDDEN_DIR_SEGMENTS = {
    "certs",
    "backups",
    ".code_backups",
    "logs",
    "cache",
    "library",
    "studio",
    "play",
    "app_packages",
    "models",
    "vendor",
    ".venv",
    ".certbot-venv",
    "xcuserdata",
    "__pycache__",
    ".gradle",
    ".kotlin",
    "DerivedData",
}

FORBIDDEN_PATH_PREFIXES = (
    "static/generated/",
    "static/generated_audio/",
    "static/generated_video/",
    "static/generated_ai/",
    "android_app/release/",
    "ios_app/release/",
    "Android/build/",
    "Android/app/build/",
)

FORBIDDEN_FILENAMES = {
    "pixelbro_data.db",
    "jarvis_data.db",
    "host_link.json",
    "host_access.json",
    "host_sessions.json",
    "host_unlock.json",
    "node.json",
    "deploy.env",
    "pairing.txt",
    "local.properties",
    "legion_test_picture.png",
    ".pixelbro_poweroff",
    ".jarvis_poweroff",
}

FORBIDDEN_SUFFIXES = (
    ".db",
    ".db-wal",
    ".db-shm",
    ".db-journal",
    ".sqlite",
    ".sqlite3",
    ".key",
    ".pem",
    ".crt",
    ".cer",
    ".p8",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".pass",
    ".token",
    ".secret",
    ".safetensors",
    ".gguf",
    ".ckpt",
    ".apk",
    ".aab",
    ".ipa",
    ".log",
)

# Public keys (*.pub) are intentionally allowed for app/worker signature verification
ALLOWED_FILENAMES = {"update_key.pub"}

CONTENT_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("PEM private key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("Hardcoded host-link JSON secret", re.compile(r'"secret"\s*:\s*"[0-9a-fA-F]{48,}"')),
    ("Hardcoded CLI/session token", re.compile(r'"cli_token"\s*:\s*"[0-9a-fA-F]{32,}"')),
    ("Hardcoded gate_seal_secret value", re.compile(r'gate_seal_secret["\']?\s*[:=]\s*["\'][0-9a-fA-F]{32,}["\']')),
    ("Hardcoded node/worker token", re.compile(r'"token"\s*:\s*"[A-Z2-9]{20,}"')),
    ("Hardcoded Tailscale auth/API key", re.compile(r"\btskey-(?:auth|api|client)-[A-Za-z0-9_-]{16,}\b")),
    ("Hardcoded GitHub token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("Hardcoded API key (OpenAI/Google)", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{32,}|AIza[0-9A-Za-z_-]{35})\b")),
    ("Hardcoded production VPS/tailnet IP", re.compile(r"\b(?:155\.133\.199\.47|100\.92\.218\.47|100\.120\.196\.14)\b")),
    ("Hardcoded production DuckDNS hostname", re.compile(r"\bpixelbro\.duckdns\.org\b", re.I)),
]

TEXT_EXTS = {
    ".py", ".js", ".ts", ".swift", ".kt", ".java", ".sh", ".zsh", ".bash", ".ps1", ".cmd", ".json",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".md", ".txt", ".html", ".css", ".xml",
    ".plist", ".service", ".env", ".gitignore", ".gitattributes", ".properties", ".kts", ".gradle",
    ".xcproj", ".pbxproj", ".entitlements",
}


def _iter_git_files(root: Path, mode: str) -> List[Path]:
    if mode == "staged":
        cmd = ["git", "-C", str(root), "diff", "--cached", "--name-only", "--diff-filter=ACMR"]
    elif mode == "worktree":
        cmd = ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"]
    else:
        cmd = ["git", "-C", str(root), "ls-files"]
    out = subprocess.check_output(cmd, text=True)
    seen = set()
    files: List[Path] = []
    for line in out.splitlines():
        rel = line.strip()
        if rel and rel not in seen:
            full = root / rel
            if mode == "worktree" and not full.exists():
                continue  # deleted from worktree (pending removal commit)
            seen.add(rel)
            files.append(full)
    return files


def _iter_dir_files(root: Path) -> List[Path]:
    files: List[Path] = []
    for p in root.rglob("*"):
        if ".git" in p.parts:
            continue
        if p.is_file():
            files.append(p)
    return files


def scan_files(root: Path, files: Iterable[Path]) -> List[str]:
    findings: List[str] = []
    self_rel = "scripts/check_no_secrets.py"
    for full in files:
        try:
            rel = full.relative_to(root).as_posix()
        except ValueError:
            rel = full.as_posix()
        parts = set(rel.split("/"))
        name = full.name
        if name in ALLOWED_FILENAMES:
            continue
        bad_dirs = parts & FORBIDDEN_DIR_SEGMENTS
        if bad_dirs:
            findings.append(f"[FORBIDDEN DIR] {rel} (contains {', '.join(sorted(bad_dirs))})")
            continue
        if any(rel.startswith(pref) for pref in FORBIDDEN_PATH_PREFIXES):
            findings.append(f"[FORBIDDEN PATH] {rel}")
            continue
        if name in FORBIDDEN_FILENAMES or (name.startswith(".env") and name != ".env.example") or name.startswith("security-audit"):
            findings.append(f"[FORBIDDEN FILE] {rel}")
            continue
        if name.lower().endswith(FORBIDDEN_SUFFIXES):
            findings.append(f"[FORBIDDEN EXT] {rel}")
            continue
        if rel == self_rel:
            continue
        if not full.exists() or full.stat().st_size > 2_000_000:
            continue
        if full.suffix.lower() not in TEXT_EXTS and full.name not in ("Dockerfile", "Makefile"):
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, pat in CONTENT_PATTERNS:
            if pat.search(text):
                findings.append(f"[SECRET MATCH: {label}] {rel}")
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify no secrets, databases, or private data exist in the repo.")
    ap.add_argument("path", nargs="?", default=".", help="Repository or directory to scan")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--git", action="store_true", help="Scan tracked git files (git ls-files)")
    mode.add_argument("--staged", action="store_true", help="Scan staged git files only (for pre-commit hook)")
    mode.add_argument("--worktree", action="store_true", help="Scan all tracked + non-ignored untracked git files")
    args = ap.parse_args()
    root = Path(args.path).resolve()
    if args.staged:
        files = _iter_git_files(root, "staged")
    elif args.worktree:
        files = _iter_git_files(root, "worktree")
    elif args.git:
        files = _iter_git_files(root, "git")
    else:
        files = _iter_dir_files(root)
    findings = scan_files(root, files)
    if findings:
        print(f"SECURITY SCAN FAILED: {len(findings)} issue(s) found in {root}:", file=sys.stderr)
        for item in findings[:80]:
            print("  -", item, file=sys.stderr)
        if len(findings) > 80:
            print(f"  ... and {len(findings) - 80} more.", file=sys.stderr)
        return 1
    print(f"SECURITY SCAN PASSED: 0 secrets, databases, or forbidden files in {len(files)} file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
