#!/usr/bin/env python3
"""Zero-leak secret & privacy scanner for sprayland-agent-kit (enforced in CI)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

SECRET_PATTERNS = [
    ("Venice API Key", re.compile(r"VENICE_(?:ADMIN|INFERENCE)_KEY_[A-Za-z0-9_\-]{12,}")),
    ("Telegram Bot Token", re.compile(r"\b\d{8,12}:AA[A-Za-z0-9_\-]{25,}\b")),
    ("GLP Pairing Code", re.compile(r"\bGLP-(?!XXXX)[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}\b")),
    ("Venice Claim Token", re.compile(r"\bvclm_[A-Za-z0-9]{20,}\b")),
    ("Studio Bearer Token", re.compile(r"\bspst_(?!REPLACE)[A-Za-z0-9_\-]{18,}\b")),
    ("GitHub Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{28,}\b")),
    ("OpenAI / Generic Secret Key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{24,}\b")),
    ("Raw EVM Private Key Assignment", re.compile(r'(?i)"privateKey"\s*:\s*"0x[0-9a-f]{64}"')),
    ("Private Tailscale Hostname", re.compile(r"\b[a-z0-9-]+\.tail[0-9a-f]{4,}\.ts\.net\b", re.I)),
    ("Hardcoded Tailscale CGNAT IP", re.compile(r"\b100\.(?:6[5-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")),
    ("Hardcoded Windows User Path", re.compile(r"[A-Za-z]:[\\/]Users[\\/](?!Public|Default|<)[A-Za-z0-9._-]+[\\/]")),
    ("Hardcoded Linux Personal Home Path", re.compile(r"/home/(?!user\b|<|runner\b)[a-z][a-z0-9_-]{2,}/")),
]

SKIP_DIRS = {".git", "__pycache__", ".tmp", "tmp", "node_modules", ".venv", "venv", ".pytest_cache", ".ruff_cache"}
SKIP_FILES = {"secret_scan.py", ".env"}
SKIP_EXTS = {".ttf", ".otf", ".png", ".jpg", ".jpeg", ".webp", ".glb", ".woff", ".woff2", ".ico"}


def scan_repo(root: Path) -> list[str]:
    findings: list[str] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.name in SKIP_FILES or p.suffix.lower() in SKIP_EXTS or p.suffix == ".env":
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for label, pat in SECRET_PATTERNS:
            for m in pat.finditer(text):
                val = m.group(0)
                if any(tok in val for tok in ("REPLACE", "TEST", "EXAMPLE", "YOUR_")):
                    continue
                findings.append(f"{p.relative_to(root)}: {label} detected ({val[:36]})")
    return findings


def main() -> int:
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
    hits = scan_repo(root)
    if hits:
        print("SECRET & PRIVACY SCAN FAILED:")
        for h in hits:
            print("  -", h)
        return 1
    print(f"SECRET SCAN PASSED (0 leaks across {root}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
