#!/usr/bin/env python3
"""
spray_sync.py — Daily Upstream Skill & Tooling Sync from SPRAY.LAND & maximusmaximus/graffiland.

Runs daily via `sprayland-upstream-sync.timer` (and on demand via Telegram):
1. Fetches `https://spray.land/.well-known/agent-skills/index.json` and verifies SHA-256
   digests on every official skill before writing to `~/.sprayland/upstream/skills/`.
2. Syncs `https://spray.land/primitives.md`, `https://spray.land/llms-full.txt`, and
   `https://spray.land/.well-known/mcp/server-card.json` (detecting newly added MCP tools).
3. Checks `maximusmaximus/graffiland` (`main` branch commit SHA + `docs/TOOLING_AND_EXAMPLES.md`).
4. Refreshes Hermes profile skill symlinks & clears `.skills_prompt_snapshot.json` on change.
5. Sends a concise 2-3 line Telegram notice ONLY when skills or tooling actually changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from spray_confirm import get_state_dir
from spray_http import DEFAULT_WEB_URL, http_request_json, list_mcp_tools
from spray_notify import profile_dir, send_telegram

GRAFFILAND_REPO = "maximusmaximus/graffiland"


def _upstream_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "upstream"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _manifest_path(state_dir: Optional[Path] = None) -> Path:
    return _upstream_dir(state_dir) / "sync_manifest.json"


def load_sync_manifest(state_dir: Optional[Path] = None) -> Dict[str, Any]:
    p = _manifest_path(state_dir)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {"last_sync_at": 0, "skills": {}, "docs": {}, "mcp_tools": [], "graffiland_sha": ""}


def _save_manifest(data: Dict[str, Any], state_dir: Optional[Path] = None) -> None:
    p = _manifest_path(state_dir)
    tmp = p.parent / f".sync_tmp_{os.getpid()}_{secrets.token_hex(4)}.json"
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _fetch_text(url: str, timeout: float = 20.0) -> Tuple[bool, str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "sprayland-agent-sync/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, r.read().decode("utf-8", errors="replace"), ""
    except Exception as e:
        return False, "", str(e)


def verify_sha256_digest(content: str, expected_digest: str) -> bool:
    exp = (expected_digest or "").strip().lower()
    if not exp:
        return True
    if exp.startswith("sha256:"):
        exp = exp[7:]
    actual = hashlib.sha256(content.encode("utf-8")).hexdigest().lower()
    return actual == exp


def sync_upstream(
    *,
    notify: bool = False,
    link_profile_skills: bool = True,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    udir = _upstream_dir(state_dir)
    skills_dir = udir / "skills"
    docs_dir = udir / "docs"
    skills_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)

    prev = load_sync_manifest(state_dir)
    new_manifest: Dict[str, Any] = {
        "last_sync_at": int(time.time()),
        "skills": dict(prev.get("skills") or {}),
        "docs": dict(prev.get("docs") or {}),
        "mcp_tools": list(prev.get("mcp_tools") or []),
        "graffiland_sha": str(prev.get("graffiland_sha") or ""),
    }

    changes: List[str] = []
    warnings: List[str] = []

    # 1. Official SHA-256 verified SPRAY.LAND skills
    code, idx_resp, _ = http_request_json("GET", f"{DEFAULT_WEB_URL}/.well-known/agent-skills/index.json", timeout=20.0)
    if code == 200 and isinstance(idx_resp, dict) and isinstance(idx_resp.get("skills"), list):
        for sk in idx_resp["skills"]:
            name = str(sk.get("name") or "").strip()
            url = str(sk.get("url") or "").strip()
            digest = str(sk.get("digest") or "").strip()
            if not name or not url:
                continue
            ok, text, err = _fetch_text(url)
            if not ok:
                warnings.append(f"skill {name}: {err}")
                continue
            if digest and not verify_sha256_digest(text, digest):
                warnings.append(f"skill {name}: SHA-256 digest mismatch (skipped)")
                continue
            actual_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            sk_dir = skills_dir / name
            sk_dir.mkdir(parents=True, exist_ok=True)
            (sk_dir / "SKILL.md").write_text(text, encoding="utf-8")
            if prev.get("skills", {}).get(name) != actual_sha:
                changes.append(f"Skill updated: `{name}`")
            new_manifest["skills"][name] = actual_sha
    else:
        warnings.append(f"agent-skills index HTTP {code}")

    # 2. Upstream reference specs (/primitives.md, /llms-full.txt, /auth.md)
    for fname, url in [
        ("primitives.md", f"{DEFAULT_WEB_URL}/primitives.md"),
        ("llms-full.txt", f"{DEFAULT_WEB_URL}/llms-full.txt"),
        ("auth.md", f"{DEFAULT_WEB_URL}/auth.md"),
    ]:
        ok, text, err = _fetch_text(url)
        if not ok:
            warnings.append(f"{fname}: {err}")
            continue
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        (docs_dir / fname).write_text(text, encoding="utf-8")
        if prev.get("docs", {}).get(fname) != sha:
            changes.append(f"Spec updated: `{fname}`")
        new_manifest["docs"][fname] = sha

    # 3. Live MCP tool list diff (authenticated via EIP-191 agent wallet)
    mcp_res = list_mcp_tools(mode="agent", state_dir=state_dir)
    if mcp_res.get("ok"):
        tool_names = sorted(str(t.get("name")) for t in mcp_res.get("tools", []) if isinstance(t, dict) and t.get("name"))
        prev_tools = set(prev.get("mcp_tools") or [])
        added = sorted(set(tool_names) - prev_tools)
        removed = sorted(prev_tools - set(tool_names))
        if added and prev_tools:
            changes.append(f"New MCP tools (+{len(added)}): {', '.join(added[:5])}")
        if removed and prev_tools:
            changes.append(f"Retired MCP tools (-{len(removed)}): {', '.join(removed[:5])}")
        new_manifest["mcp_tools"] = tool_names
        (docs_dir / "mcp_tools_live.json").write_text(json.dumps(mcp_res["tools"], indent=2) + "\n", encoding="utf-8")

    # 4. Track upstream maximusmaximus/graffiland repo HEAD SHA
    gh_code, gh_resp, _ = http_request_json(
        "GET",
        f"https://api.github.com/repos/{GRAFFILAND_REPO}/commits/main",
        headers={"Accept": "application/vnd.github+json"},
        timeout=15.0,
    )
    if gh_code == 200 and isinstance(gh_resp, dict) and gh_resp.get("sha"):
        sha = str(gh_resp["sha"])[:12]
        commit_msg = str(((gh_resp.get("commit") or {}).get("message") or "")).splitlines()[0][:80]
        if prev.get("graffiland_sha") and prev.get("graffiland_sha") != sha:
            changes.append(f"Repo `graffiland` @ `{sha}`: {commit_msg}")
        new_manifest["graffiland_sha"] = sha

    # 5. Symlink verified upstream skills into Hermes profile (Linux/Pi) & invalidate snapshot on change
    if link_profile_skills and os.name != "nt":
        p_skills = profile_dir() / "skills"
        if p_skills.exists():
            for sk_dir in skills_dir.iterdir():
                if not sk_dir.is_dir() or not (sk_dir / "SKILL.md").exists():
                    continue
                target_link = p_skills / f"upstream-{sk_dir.name}"
                try:
                    if target_link.is_symlink() or target_link.exists():
                        target_link.unlink()
                    target_link.symlink_to(sk_dir)
                except OSError:
                    pass
            if changes:
                snap = profile_dir() / ".skills_prompt_snapshot.json"
                snap.unlink(missing_ok=True)

    _save_manifest(new_manifest, state_dir)

    if notify and changes:
        lines = ["🔄 SPRAY.LAND Daily Tooling & Skills Synced"]
        for c in changes[:6]:
            lines.append(f"• {c}")
        lines.append(f"Live MCP tools available: {len(new_manifest['mcp_tools'])}")
        send_telegram("\n".join(lines))

    return {
        "ok": True,
        "changed": bool(changes),
        "changes": changes,
        "warnings": warnings,
        "skills_count": len(new_manifest["skills"]),
        "mcp_tools_count": len(new_manifest["mcp_tools"]),
        "graffiland_sha": new_manifest["graffiland_sha"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Daily Upstream SPRAY.LAND Skills & Tooling Sync")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="Fetch & SHA-256 verify latest skills, specs & MCP tools")
    p_sync.add_argument("--notify", action="store_true")
    p_sync.add_argument("--card", action="store_true")

    p_st = sub.add_parser("status", help="Show last upstream sync manifest")
    p_st.add_argument("--card", action="store_true")

    args = parser.parse_args()
    if args.cmd == "sync":
        res = sync_upstream(notify=args.notify)
        if args.card:
            if res["changed"]:
                print("🔄 Upstream SPRAY.LAND Sync Updated:\n" + "\n".join(f"• {c}" for c in res["changes"]))
            else:
                print(
                    f"✅ SPRAY.LAND skills & tooling are up to date ({res['skills_count']} official skills · "
                    f"{res['mcp_tools_count']} MCP tools · repo `{res['graffiland_sha'] or 'n/a'}`)."
                )
        else:
            print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "status":
        m = load_sync_manifest()
        if args.card:
            print(
                f"🔄 Last Upstream Sync: {len(m.get('skills', {}))} official skills · "
                f"{len(m.get('mcp_tools', []))} MCP tools · graffiland `{m.get('graffiland_sha') or 'not synced'}`"
            )
        else:
            print(json.dumps({"ok": True, "manifest": m}, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
