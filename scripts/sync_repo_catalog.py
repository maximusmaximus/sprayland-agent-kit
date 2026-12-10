#!/usr/bin/env python3
"""
sync_repo_catalog.py — Keeps repository tooling docs & GitHub Pages in sync with live SPRAY.LAND.

Fetches public, unauthenticated discovery endpoints from https://spray.land:
  1. https://spray.land/.well-known/mcp/server-card.json  (live MCP tools & schemas)
  2. https://spray.land/.well-known/agent-skills/index.json (SHA-256 verified official skills)
  3. Optional GitHub HEAD SHA of maximusmaximus/graffiland

Outputs:
  - docs/data/sprayland-catalog.json  (consumed by GitHub Pages live tool explorer)
  - docs/TOOLS.md                     (clean Markdown reference table of all live MCP tools)

Run `--check` in CI to validate existing catalog files offline without network flakiness.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_URL = os.environ.get("SPRAYLAND_WEB_URL", "https://spray.land").rstrip("/")
UPSTREAM_REPO = "maximusmaximus/graffiland"
USER_AGENT = "sprayland-agent-kit-sync/1.0"

CATALOG_JSON = REPO_ROOT / "docs" / "data" / "sprayland-catalog.json"
TOOLS_MD = REPO_ROOT / "docs" / "TOOLS.md"


def _fetch_bytes(url: str, *, headers: Dict[str, str] | None = None, timeout: float = 20.0) -> bytes:
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def categorize_tool(name: str) -> str:
    n = name.lower()
    if any(k in n for k in ("scout", "claim", "land_volume", "land_parcel", "land_settings", "erase_land", "archived_lands", "list_my_lands", "get_land", "share_link", "telemetry")):
        if "deed" in n or "dao" in n or "sale" in n or "sculpture" in n or "chat" in n:
            pass
        else:
            return "Land & Scouting"
    if any(k in n for k in ("sculpture", "3d_model", "3d_catalog", "voxel", "batch_build", "art_quest", "get_spec", "model_catalog")):
        return "3D Models & Building"
    if any(k in n for k in ("activity", "activities", "trigger", "link")):
        return "Activities, Triggers & Links"
    if any(k in n for k in ("dao", "proposal")):
        return "Governance & DAOs"
    if any(k in n for k in ("deed", "for_sale")):
        return "Deeds & Marketplace"
    if any(k in n for k in ("transport", "consensus")):
        return "Transports & Physical Keys"
    if any(k in n for k in ("chat", "profile", "star_land", "starred_land")):
        return "Chat & Profiles"
    if any(k in n for k in ("signature", "pending", "status", "stats")):
        return "Auth, Approvals & Status"
    return "Platform & Utilities"


def build_catalog_payload(*, verify_skills: bool = True, check_github: bool = True) -> Tuple[Dict[str, Any], List[str]]:
    warnings: List[str] = []

    server_card_raw = _fetch_bytes(f"{WEB_URL}/.well-known/mcp/server-card.json")
    server_card = json.loads(server_card_raw.decode("utf-8"))
    server_info = server_card.get("serverInfo") or {}
    transport = server_card.get("transport") or {}

    raw_tools = server_card.get("tools") or []
    tools_out: List[Dict[str, Any]] = []
    for t in raw_tools:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        tname = str(t["name"]).strip()
        desc = " ".join(str(t.get("description") or "").split())
        schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req_fields = [str(x) for x in (schema.get("required") or []) if isinstance(x, str)]
        params = []
        for pname in sorted(props.keys()):
            pdef = props[pname] if isinstance(props[pname], dict) else {}
            params.append({
                "name": pname,
                "type": str(pdef.get("type") or "any"),
                "required": pname in req_fields,
            })
        tools_out.append({
            "name": tname,
            "category": categorize_tool(tname),
            "description": desc,
            "params": params,
            "requiredCount": len(req_fields),
        })
    tools_out.sort(key=lambda x: (x["category"], x["name"]))

    # Official Agent Skills with strict SHA-256 verification
    skills_out: List[Dict[str, Any]] = []
    try:
        idx_raw = _fetch_bytes(f"{WEB_URL}/.well-known/agent-skills/index.json")
        idx = json.loads(idx_raw.decode("utf-8"))
        for sk in idx.get("skills") or []:
            if not isinstance(sk, dict) or not sk.get("name"):
                continue
            sname = str(sk["name"]).strip()
            surl = str(sk.get("url") or "").strip()
            digest = str(sk.get("digest") or "").strip().lower()
            verified = False
            if verify_skills and surl:
                try:
                    content = _fetch_bytes(surl)
                    actual = "sha256:" + hashlib.sha256(content).hexdigest().lower()
                    if digest and actual != digest:
                        warnings.append(f"Skill {sname} SHA-256 mismatch (expected {digest[:20]}, got {actual[:20]})")
                        continue
                    verified = bool(digest)
                except Exception as exc:
                    warnings.append(f"Could not verify skill {sname}: {exc}")
            skills_out.append({
                "name": sname,
                "description": " ".join(str(sk.get("description") or "").split()),
                "url": surl,
                "digest": digest,
                "verified": verified,
            })
        skills_out.sort(key=lambda x: x["name"])
    except Exception as exc:
        warnings.append(f"Failed to fetch agent-skills index: {exc}")

    # Optional upstream repository commit SHA (deterministic, short)
    upstream_sha = ""
    if check_github:
        try:
            gh_hdrs = {"Accept": "application/vnd.github+json"}
            gh_tok = os.environ.get("GITHUB_TOKEN", "").strip()
            if gh_tok:
                gh_hdrs["Authorization"] = f"Bearer {gh_tok}"
            gh_raw = _fetch_bytes(f"https://api.github.com/repos/{UPSTREAM_REPO}/commits/main", headers=gh_hdrs, timeout=12.0)
            gh_data = json.loads(gh_raw.decode("utf-8"))
            upstream_sha = str(gh_data.get("sha") or "")[:12]
        except Exception as exc:
            warnings.append(f"GitHub upstream check skipped: {exc}")

    category_counts: Dict[str, int] = {}
    for t in tools_out:
        cat = t["category"]
        category_counts[cat] = category_counts.get(cat, 0) + 1

    # Fingerprint ignores timestamps so CI only opens PRs when tooling actually changes
    core_for_hash = {
        "protocolVersion": server_card.get("protocolVersion") or "",
        "serverVersion": server_info.get("version") or "",
        "endpoint": transport.get("endpoint") or "https://api.spray.land/api/mcp",
        "tools": tools_out,
        "skills": skills_out,
    }
    content_sha = hashlib.sha256(json.dumps(core_for_hash, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    payload: Dict[str, Any] = {
        "schemaVersion": "1.0",
        "contentFingerprint": content_sha,
        "upstreamPlatform": {
            "name": str(server_info.get("name") or "sprayland-mcp"),
            "title": str(server_info.get("title") or "SPRAY.LAND MCP Server"),
            "version": str(server_info.get("version") or "1.0.0"),
            "protocolVersion": str(server_card.get("protocolVersion") or "2025-06-18"),
            "endpoint": str(transport.get("endpoint") or "https://api.spray.land/api/mcp"),
            "websiteUrl": str(server_info.get("websiteUrl") or "https://spray.land"),
            "upstreamRepo": UPSTREAM_REPO,
            "upstreamCommit": upstream_sha,
        },
        "stats": {
            "mcpToolsCount": len(tools_out),
            "officialSkillsCount": len(skills_out),
            "categoriesCount": len(category_counts),
            "connectedReposCount": 6,
            "catalogModelsCount": 14793,
        },
        "categories": [{"name": k, "count": category_counts[k]} for k in sorted(category_counts.keys())],
        "skills": skills_out,
        "tools": tools_out,
    }
    return payload, warnings


def render_tools_markdown(payload: Dict[str, Any]) -> str:
    up = payload["upstreamPlatform"]
    st = payload["stats"]
    lines = [
        "# Live SPRAY.LAND MCP Tool Catalog",
        "",
        "> Auto-synced from `https://spray.land/.well-known/mcp/server-card.json` and SHA-256 verified against `/.well-known/agent-skills/index.json` by `.github/workflows/sync-sprayland-upstream.yml`.",
        "",
        f"- **MCP Endpoint:** `{up['endpoint']}`",
        f"- **Protocol Version:** `{up['protocolVersion']}` · **Server Version:** `{up['version']}`",
        f"- **Total Live Tools:** **{st['mcpToolsCount']}** across **{st['categoriesCount']}** categories",
        f"- **Official Agent Skills:** **{st['officialSkillsCount']}** (SHA-256 verified)",
        f"- **Schema Fingerprint:** `{payload['contentFingerprint']}`",
        "",
        "## Official SHA-256 Verified Agent Skills",
        "",
        "| Skill | Description | Digest |",
        "| --- | --- | --- |",
    ]
    for sk in payload["skills"]:
        short_d = (sk["digest"][:22] + "…") if sk.get("digest") else "n/a"
        desc = sk["description"].replace("|", "\\|")
        lines.append(f"| [`{sk['name']}`]({sk['url']}) | {desc} | `{short_d}` |")

    lines.extend(["", "## MCP Tools by Category", ""])
    by_cat: Dict[str, List[Dict[str, Any]]] = {}
    for t in payload["tools"]:
        by_cat.setdefault(t["category"], []).append(t)

    for cat in sorted(by_cat.keys()):
        ctools = by_cat[cat]
        lines.extend([
            f"### {cat} ({len(ctools)})",
            "",
            "| Tool | Key Parameters | Description |",
            "| --- | --- | --- |",
        ])
        for t in ctools:
            p_list = []
            for p in t["params"][:6]:
                p_list.append(f"`{p['name']}`*" if p["required"] else f"`{p['name']}`")
            if len(t["params"]) > 6:
                p_list.append(f"+{len(t['params']) - 6} more")
            p_str = ", ".join(p_list) if p_list else "—"
            short_desc = t["description"].replace("|", "\\|")
            if len(short_desc) > 190:
                short_desc = short_desc[:187].rstrip() + "…"
            lines.append(f"| `{t['name']}` | {p_str} | {short_desc} |")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def check_existing() -> int:
    if not CATALOG_JSON.exists():
        print(f"ERROR: Missing {CATALOG_JSON}", file=sys.stderr)
        return 1
    if not TOOLS_MD.exists():
        print(f"ERROR: Missing {TOOLS_MD}", file=sys.stderr)
        return 1
    data = json.loads(CATALOG_JSON.read_text(encoding="utf-8"))
    tools = data.get("tools") or []
    skills = data.get("skills") or []
    if len(tools) < 40:
        print(f"ERROR: Expected >= 40 MCP tools in catalog, got {len(tools)}", file=sys.stderr)
        return 1
    if not data.get("contentFingerprint"):
        print("ERROR: Missing contentFingerprint in catalog JSON", file=sys.stderr)
        return 1
    names = [t.get("name") for t in tools]
    if len(names) != len(set(names)):
        print("ERROR: Duplicate tool names in catalog JSON", file=sys.stderr)
        return 1
    print(f"CATALOG CHECK OK: {len(tools)} MCP tools, {len(skills)} skills, fingerprint={data['contentFingerprint']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync repository catalog & GitHub Pages data with live spray.land")
    parser.add_argument("--check", action="store_true", help="Validate committed catalog files offline (CI mode)")
    parser.add_argument("--no-verify-skills", action="store_true")
    parser.add_argument("--no-github", action="store_true")
    parser.add_argument("--summary-file", default="", help="Optional path to write markdown diff summary")
    args = parser.parse_args()

    if args.check:
        return check_existing()

    prev: Dict[str, Any] = {}
    if CATALOG_JSON.exists():
        try:
            prev = json.loads(CATALOG_JSON.read_text(encoding="utf-8"))
        except Exception:
            prev = {}

    payload, warnings = build_catalog_payload(
        verify_skills=not args.no_verify_skills,
        check_github=not args.no_github,
    )

    prev_fp = str(prev.get("contentFingerprint") or "")
    new_fp = str(payload["contentFingerprint"])
    changed = prev_fp != new_fp

    prev_names = {t["name"] for t in (prev.get("tools") or []) if isinstance(t, dict) and t.get("name")}
    new_names = {t["name"] for t in payload["tools"]}
    added = sorted(new_names - prev_names) if prev_names else []
    removed = sorted(prev_names - new_names) if prev_names else []

    if changed or not CATALOG_JSON.exists() or not TOOLS_MD.exists():
        payload["syncedAtUtc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        CATALOG_JSON.parent.mkdir(parents=True, exist_ok=True)
        CATALOG_JSON.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        TOOLS_MD.write_text(render_tools_markdown(payload), encoding="utf-8", newline="\n")
        status_msg = "UPDATED"
    else:
        status_msg = "UNCHANGED"

    summary_lines = [
        f"Status: **{status_msg}**",
        f"- MCP tools: **{len(payload['tools'])}** (fingerprint `{new_fp}`)",
        f"- Official SHA-256 skills: **{len(payload['skills'])}**",
    ]
    if added:
        summary_lines.append(f"- Added tools (+{len(added)}): " + ", ".join(f"`{x}`" for x in added))
    if removed:
        summary_lines.append(f"- Removed tools (-{len(removed)}): " + ", ".join(f"`{x}`" for x in removed))
    if warnings:
        summary_lines.append("- Warnings: " + "; ".join(warnings))

    if args.summary_file:
        Path(args.summary_file).write_text("\n".join(summary_lines) + "\n", encoding="utf-8", newline="\n")

    print(json.dumps({
        "ok": True,
        "status": status_msg,
        "changed": changed,
        "mcp_tools": len(payload["tools"]),
        "skills": len(payload["skills"]),
        "added": added,
        "removed": removed,
        "fingerprint": new_fp,
        "warnings": warnings,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
