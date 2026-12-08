#!/usr/bin/env python3
"""
spray_venice.py — Venice M-Tier ($3/day) Uncensored-First Auto-Router, Weekly Model Sync,
Daily Budget Guardrails & Optional Allocation Claim Client.

Features:
1. Queries live `GET https://api.venice.ai/api/v1/models` every week (or on demand).
2. Ranks every live model across 5 specialized SPRAY.LAND roles using Uncensored-First
   scoring (prefers uncensored/abliterated/heretic + private ZDR/E2EE models with strict
   capability gates for tool-calling, reasoning, vision, and $3/day M-tier cost fit):
     - main_loop      : Telegram + 60 MCP tools + concise cards
     - architect_3d   : Custom 3D .glb/voxel generator + spray-activity-v1 blueprints
     - vision_qa      : 3D preview inspection, land OG previews, camera snapshots
     - fast_scout     : Land scouting summaries, daily skill diffs, compression, titles
     - e2ee_fallback  : Hardware TEE E2EE failover & sensitive owner audits
3. Auto-applies upgrades into `~/.hermes/profiles/sprayland/config.yaml` and
   `~/.sprayland/model_routing.json`, and sends a simple plain-English Telegram changelog
   ONLY when models actually changed.
4. Checks live daily USD remaining vs the $3.00/day EPOCH cap, warns at 80%, and throttles
   non-essential heavy calls at 95% until UTC epoch reset.
5. Optionally claims delegated key allocation tokens (`vclm_...`) when `VENICE_ALLOCATION_ENDPOINTS` is configured.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from spray_confirm import get_state_dir
from spray_crypto import mask_token, redact_secrets
from spray_http import http_request_json
from spray_notify import load_profile_env, profile_dir, send_telegram

VENICE_BASE_URL = os.environ.get("VENICE_BASE_URL", "https://api.venice.ai/api/v1").rstrip("/")
DEFAULT_ALLOCATION_ENDPOINTS: List[str] = []

ROLE_LABELS = {
    "main_loop": ("Main Agent & 56 MCP Tools", "venice-spray-main"),
    "architect_3d": ("Custom 3D & Activity Architect", "venice-spray-architect"),
    "vision_qa": ("3D Preview & Vision QA", "venice-spray-vision"),
    "fast_scout": ("Fast Scout, Sync & Compression", "venice-spray-fast"),
    "e2ee_fallback": ("Hardware TEE E2EE Fallback", "venice-spray-e2ee"),
}

DEFAULT_ROUTING: Dict[str, Dict[str, Any]] = {
    "main_loop": {
        "model": "deepseek-v4-1-flash-1017-uncensored",
        "privacy": "private",
        "pricing": "$0.33 / $1.32",
        "why": "Venice function_calling_default, 1M ctx, uncensored ZDR",
    },
    "architect_3d": {
        "model": "abliteration-abliterated-model-large-v2",
        "privacy": "anonymized",
        "pricing": "$3.00 / $5.00",
        "why": "Flagship uncensored reasoning for custom 3D & Activity JSON",
    },
    "vision_qa": {
        "model": "deepseek-v4-1-flash-1017-uncensored",
        "privacy": "private",
        "pricing": "$0.33 / $1.32",
        "why": "Uncensored ZDR multimodal vision for 3D previews & AR shots",
    },
    "fast_scout": {
        "model": "glm-5-3-flash-uncensored",
        "privacy": "private",
        "pricing": "$0.165 / $0.55",
        "why": "Ultra-fast 1M ctx uncensored ZDR for scouting & skill diffs",
    },
    "e2ee_fallback": {
        "model": "e2ee-deepseek-v4-1-flash-1017-abliterated",
        "privacy": "private",
        "pricing": "$0.375 / $1.50",
        "why": "Hardware enclave E2EE uncensored failover",
    },
}


def routing_file(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "model_routing.json"


def load_routing(state_dir: Optional[Path] = None) -> Dict[str, Any]:
    p = routing_file(state_dir)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("roles"), dict):
                return d
        except Exception:
            pass
    return {
        "policy": "uncensored-first",
        "tier": "M",
        "daily_budget_usd": 3.0,
        "updated_at": 0,
        "roles": json.loads(json.dumps(DEFAULT_ROUTING)),
    }


def save_routing(data: Dict[str, Any], state_dir: Optional[Path] = None) -> None:
    p = routing_file(state_dir)
    tmp = p.parent / f".mr_tmp_{os.getpid()}_{secrets.token_hex(4)}.json"
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def resolve_venice_key() -> str:
    env = load_profile_env()
    return (env.get("VENICE_API_KEY") or "").strip()


def _is_uncensored_model(mid: str, traits: List[str]) -> bool:
    low = mid.lower()
    if any(k in low for k in ("uncensored", "abliterated", "heretic", "venice-uncensored")):
        return True
    if any("uncensored" in str(t).lower() for t in traits):
        return True
    return False


def _is_e2ee_model(mid: str) -> bool:
    return mid.lower().startswith("e2ee-")


def _model_price_tuple(ms: Dict[str, Any]) -> Tuple[float, float]:
    p = ms.get("pricing") or {}
    pin = float((p.get("input") or {}).get("usd") or 0.0)
    pout = float((p.get("output") or {}).get("usd") or 0.0)
    return pin, pout


def score_models_for_roles(live_models: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """
    Uncensored-First Multi-Role Router for M-tier ($3/day) Venice budgets.
    Evaluates live Venice `/api/v1/models` and selects the strongest model for each
    of the 5 SPRAY.LAND functions.
    """
    candidates: List[Dict[str, Any]] = []
    for m in live_models:
        mid = str(m.get("id") or "").strip()
        if not mid:
            continue
        ms = m.get("model_spec") or {}
        if ms.get("offline") is True:
            continue
        caps = ms.get("capabilities") or {}
        traits = [str(t) for t in (ms.get("traits") or [])]
        pin, pout = _model_price_tuple(ms)
        ctx = int(ms.get("availableContextTokens") or 0)
        priv = str(ms.get("privacy") or "unknown").lower()
        unc = _is_uncensored_model(mid, traits)
        e2ee = _is_e2ee_model(mid)
        candidates.append(
            {
                "id": mid,
                "privacy": priv,
                "ctx": ctx,
                "fc": bool(caps.get("supportsFunctionCalling")),
                "vis": bool(caps.get("supportsVision")),
                "reas": bool(caps.get("supportsReasoning")),
                "pin": pin,
                "pout": pout,
                "traits": traits,
                "unc": unc,
                "e2ee": e2ee,
                "pricing": f"${pin:g} / ${pout:g}",
            }
        )

    def pick(role: str) -> Dict[str, Any]:
        best_score = -1e9
        best_c: Optional[Dict[str, Any]] = None
        for c in candidates:
            mid = c["id"]
            if "role-play" in mid.lower() or "embed" in mid.lower():
                continue
            cost = c["pin"] + c["pout"] * 0.35

            if role == "main_loop":
                if not c["fc"] or c["ctx"] < 128000:
                    continue
                if cost > 3.0:  # keep main chat loop well within $3/day M-tier budget
                    continue
                score = 0.0
                if c["unc"]:
                    score += 65.0
                if c["privacy"] == "private":
                    score += 20.0
                if "function_calling_default" in c["traits"]:
                    score += 35.0
                if "default" in c["traits"] or "app_default" in c["traits"]:
                    score += 18.0
                if c["reas"]:
                    score += 12.0
                if c["vis"]:
                    score += 10.0
                if c["ctx"] >= 500000:
                    score += 10.0
                if c["e2ee"]:
                    score -= 6.0  # keep non-E2EE primary for speed, reserve E2EE for fallback
                score -= cost * 8.0

            elif role == "architect_3d":
                if not c["fc"] or not c["reas"] or c["ctx"] < 128000:
                    continue
                if cost > 8.5:  # M-tier guardrail (avoid $25/1M XL flagship blowouts)
                    continue
                score = 0.0
                if c["unc"]:
                    score += 60.0
                if "large" in mid.lower() or "pro" in mid.lower() or "max" in mid.lower():
                    score += 28.0
                if "v2" in mid.lower() or "v4" in mid.lower() or "5-3" in mid.lower():
                    score += 14.0
                if "default_code" in c["traits"] or "most_intelligent" in c["traits"]:
                    score += 22.0
                if c["privacy"] == "private":
                    score += 10.0
                if c["ctx"] >= 500000:
                    score += 10.0
                # Mild preference for stronger flagship tier over tiny flash for 3D CAD JSON
                score += min(cost, 4.5) * 4.0

            elif role == "vision_qa":
                if not c["vis"] or not c["fc"]:
                    continue
                if cost > 4.0:
                    continue
                score = 0.0
                if c["unc"]:
                    score += 65.0
                if c["privacy"] == "private":
                    score += 22.0
                if "default_vision" in c["traits"]:
                    score += 26.0
                if "function_calling_default" in c["traits"]:
                    score += 15.0
                if c["reas"]:
                    score += 12.0
                if c["ctx"] >= 256000:
                    score += 8.0
                score -= cost * 8.0

            elif role == "fast_scout":
                if not c["fc"] or c["ctx"] < 128000:
                    continue
                if cost > 1.2:
                    continue
                score = 0.0
                if c["unc"]:
                    score += 65.0
                if c["privacy"] == "private":
                    score += 22.0
                if "flash" in mid.lower() or "lite" in mid.lower():
                    score += 18.0
                if c["ctx"] >= 500000:
                    score += 12.0
                if c["reas"]:
                    score += 8.0
                if c["vis"]:
                    score += 6.0
                score -= cost * 25.0

            elif role == "e2ee_fallback":
                if not c["e2ee"] or not c["fc"]:
                    continue
                if cost > 4.5:
                    continue
                score = 0.0
                if c["unc"]:
                    score += 70.0
                if c["reas"]:
                    score += 18.0
                if c["ctx"] >= 500000:
                    score += 14.0
                if c["vis"]:
                    score += 8.0
                score -= cost * 6.0
            else:
                continue

            if score > best_score:
                best_score = score
                best_c = c

        if not best_c:
            return dict(DEFAULT_ROUTING[role])

        reasons = []
        if best_c["unc"]:
            reasons.append("uncensored")
        if best_c["e2ee"]:
            reasons.append("Hardware TEE E2EE")
        elif best_c["privacy"] == "private":
            reasons.append("private ZDR")
        if best_c["ctx"] >= 1000000:
            reasons.append("1M ctx")
        elif best_c["ctx"] >= 200000:
            reasons.append(f"{best_c['ctx'] // 1000}k ctx")
        if best_c["traits"]:
            reasons.append(", ".join(best_c["traits"][:2]))
        return {
            "model": best_c["id"],
            "privacy": best_c["privacy"],
            "pricing": best_c["pricing"],
            "score": round(best_score, 1),
            "why": " · ".join(reasons) or "top live Venice fit",
        }

    return {role: pick(role) for role in ROLE_LABELS}


def fetch_live_venice_models(api_key: str = "") -> Tuple[bool, List[Dict[str, Any]], str]:
    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    code, resp, _ = http_request_json("GET", f"{VENICE_BASE_URL}/models", headers=headers, timeout=20.0)
    if code == 200 and isinstance(resp, dict) and isinstance(resp.get("data"), list):
        return True, resp["data"], ""
    return False, [], f"HTTP {code}: {redact_secrets(str(resp)[:200])}"


def fetch_key_budget(api_key: str = "") -> Dict[str, Any]:
    key = api_key or resolve_venice_key()
    if not key:
        return {"ok": False, "error": "VENICE_API_KEY not configured."}
    code, resp, _ = http_request_json(
        "GET",
        f"{VENICE_BASE_URL}/api_keys/rate_limits",
        headers={"Authorization": f"Bearer {key}"},
        timeout=15.0,
    )
    if code != 200 or not isinstance(resp, dict):
        return {"ok": False, "http_status": code, "error": redact_secrets(str(resp)[:200])}
    data = resp.get("data") or resp
    balances = data.get("balances") or {}
    remaining_usd = float(balances.get("USD") or 0.0)
    env = load_profile_env()
    daily_cap = float(env.get("VENICE_DAILY_BUDGET_USD") or 3.0)
    warn_ratio = float(env.get("VENICE_WARN_RATIO") or 0.80)
    throttle_ratio = float(env.get("VENICE_THROTTLE_RATIO") or 0.95)
    used_est = max(0.0, daily_cap - remaining_usd)
    used_ratio = min(1.0, used_est / max(daily_cap, 0.01))
    mode = "NORMAL"
    if remaining_usd <= daily_cap * (1.0 - throttle_ratio) or remaining_usd <= 0.15:
        mode = "THROTTLED"
    elif used_ratio >= warn_ratio:
        mode = "ECONOMY"
    return {
        "ok": True,
        "masked_key": mask_token(key),
        "api_tier": (data.get("apiTier") or {}).get("id", "paid"),
        "remaining_usd": round(remaining_usd, 4),
        "daily_cap_usd": round(daily_cap, 2),
        "used_est_usd": round(used_est, 4),
        "used_pct": round(used_ratio * 100.0, 1),
        "budget_mode": mode,
        "next_reset_utc": data.get("nextEpochBegins") or "",
    }


def apply_routing_to_config_yaml(roles: Dict[str, Dict[str, Any]], config_path: Optional[Path] = None) -> bool:
    """Update provider and default/auxiliary model IDs inside Hermes profile config.yaml."""
    cfg = config_path or (profile_dir() / "config.yaml")
    if not cfg.exists():
        return False
    original = cfg.read_text(encoding="utf-8")
    updated = original

    main_m = roles["main_loop"]["model"]
    arch_m = roles["architect_3d"]["model"]
    vis_m = roles["vision_qa"]["model"]
    fast_m = roles["fast_scout"]["model"]
    e2ee_m = roles["e2ee_fallback"]["model"]

    # Update top-level default model under model:
    updated = re.sub(
        r"(?m)^(  default:\s*)[A-Za-z0-9._:-]+(\s*)$",
        rf"\g<1>{main_m}\g<2>",
        updated,
        count=1,
    )

    # Update named provider blocks & auxiliary/fallback blocks
    replacements = [
        ("venice-spray-main", main_m),
        ("venice-spray-architect", arch_m),
        ("venice-spray-vision", vis_m),
        ("venice-spray-fast", fast_m),
        ("venice-spray-e2ee", e2ee_m),
    ]
    for prov, model_id in replacements:
        # Provider definition block
        updated = re.sub(
            rf"(?ms)(  {re.escape(prov)}:\n(?:    [^\n]+\n)*?    model:\s*)[A-Za-z0-9._:-]+",
            rf"\g<1>{model_id}",
            updated,
        )
        # Fallback / auxiliary lines referencing custom:<prov>
        updated = re.sub(
            rf"(?ms)(provider:\s*custom:{re.escape(prov)}\n\s+model:\s*)[A-Za-z0-9._:-]+",
            rf"\g<1>{model_id}",
            updated,
        )

    if updated != original:
        tmp = cfg.parent / f".cfg_tmp_{os.getpid()}_{secrets.token_hex(4)}.yaml"
        tmp.write_text(updated, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, cfg)
        return True
    return False


def refresh_weekly_models(
    *,
    apply_changes: bool = True,
    notify: bool = False,
    restart_if_changed: bool = False,
    state_dir: Optional[Path] = None,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Pull live Venice models, recompute Uncensored-First routing, apply & message changelog."""
    key = resolve_venice_key()
    ok, live_models, err = fetch_live_venice_models(key)
    if not ok:
        return {"ok": False, "error": err}

    prev = load_routing(state_dir)
    prev_roles = prev.get("roles") or {}
    new_roles = score_models_for_roles(live_models)

    changes: List[Dict[str, str]] = []
    for role, (label, _prov) in ROLE_LABELS.items():
        old_m = (prev_roles.get(role) or {}).get("model", "")
        new_m = new_roles[role]["model"]
        if old_m != new_m:
            changes.append(
                {
                    "role": role,
                    "label": label,
                    "old_model": old_m or "(unset)",
                    "new_model": new_m,
                    "why": new_roles[role].get("why", ""),
                }
            )

    config_changed = False
    if apply_changes:
        new_state = {
            "policy": "uncensored-first",
            "tier": "M",
            "daily_budget_usd": float(load_profile_env().get("VENICE_DAILY_BUDGET_USD") or 3.0),
            "updated_at": int(time.time()),
            "live_catalog_count": len(live_models),
            "roles": new_roles,
        }
        save_routing(new_state, state_dir)
        config_changed = apply_routing_to_config_yaml(new_roles, config_path=config_path)

    restarted = False
    if restart_if_changed and (changes or config_changed):
        repo_root = Path(__file__).resolve().parent.parent
        restart_sh = repo_root / "bin" / "spray_restart_safe.sh"
        if restart_sh.exists() and os.name != "nt":
            r = subprocess.run(
                ["bash", str(restart_sh), "--no-notify", "--reason", "weekly-venice-model-refresh"],
                capture_output=True,
                text=True,
                timeout=45,
            )
            restarted = r.returncode == 0

    if notify and changes:
        lines = ["🧠 SPRAY.LAND AI Models Updated (Weekly Venice Sync)"]
        for ch in changes:
            lines.append(f"• {ch['label']}: {ch['new_model']} (was {ch['old_model']})")
        lines.append("All active tasks continue normally under your $3/day M-tier budget.")
        send_telegram("\n".join(lines))

    return {
        "ok": True,
        "live_catalog_count": len(live_models),
        "changed": bool(changes),
        "changes": changes,
        "config_updated": config_changed,
        "restarted": restarted,
        "roles": new_roles,
    }


def venice_chat_complete(
    *,
    role: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 1200,
    temperature: float = 0.3,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Call Venice chat completions using the role's active routed model with graceful budget throttling."""
    key = resolve_venice_key()
    if not key:
        return {"ok": False, "error": "VENICE_API_KEY not configured."}

    routing = load_routing(state_dir)
    roles = routing.get("roles") or DEFAULT_ROUTING
    chosen_role = role if role in roles else "main_loop"

    # Graceful daily budget throttle: downgrade heavy architect to fast_scout if <$0.45 left
    budget = fetch_key_budget(key)
    if budget.get("ok") and budget.get("budget_mode") in ("ECONOMY", "THROTTLED") and chosen_role == "architect_3d":
        chosen_role = "fast_scout"

    model = roles[chosen_role]["model"]
    code, resp, _ = http_request_json(
        "POST",
        f"{VENICE_BASE_URL}/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        body={
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        },
        timeout=55.0,
    )
    if code == 200 and isinstance(resp, dict) and resp.get("choices"):
        content = ((resp["choices"][0].get("message") or {}).get("content") or "").strip()
        return {"ok": True, "role": chosen_role, "model": model, "content": content}
    return {"ok": False, "role": chosen_role, "model": model, "http_status": code, "error": redact_secrets(str(resp)[:260])}


# ---------------------------------------------------------------------------
# Optional Key Allocation Claiming (configured via VENICE_ALLOCATION_ENDPOINTS)
# ---------------------------------------------------------------------------

def _allocation_endpoints() -> List[str]:
    raw = (load_profile_env().get("VENICE_ALLOCATION_ENDPOINTS") or "").strip()
    if raw:
        eps = [x.strip().rstrip("/") for x in raw.split(",") if x.strip()]
        if eps:
            return eps
    return list(DEFAULT_ALLOCATION_ENDPOINTS)


def claim_allocation_token(token_or_url: str, *, agent_id: str = "sprayland") -> Dict[str, Any]:
    m = re.search(r"(vclm_[A-Za-z0-9]+)", token_or_url or "")
    if not m:
        return {"ok": False, "error": "Could not find a vclm_... claim token."}
    token = m.group(1)

    endpoints = _allocation_endpoints()
    if not endpoints:
        return {"ok": False, "error": "Set VENICE_ALLOCATION_ENDPOINTS (or set VENICE_API_KEY directly in .env)."}
    last_err = "All configured allocation endpoints unreachable"
    for ep in endpoints:
        code, resp, _ = http_request_json(
            "POST",
            f"{ep}/api/allocations/{token}/claim",
            body={"agent_id": agent_id},
            timeout=15.0,
        )
        if code == 200 and isinstance(resp, dict) and str(resp.get("api_key") or resp.get("apiKey") or "").startswith("VENICE_"):
            raw_key = str(resp.get("api_key") or resp.get("apiKey")).strip()
            env_path = profile_dir() / ".env"
            env_path.parent.mkdir(parents=True, exist_ok=True)
            lines = []
            if env_path.exists():
                lines = [ln for ln in env_path.read_text(encoding="utf-8", errors="replace").splitlines() if not ln.startswith("VENICE_API_KEY=")]
            lines.append(f"VENICE_API_KEY={raw_key}")
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            try:
                os.chmod(env_path, 0o600)
            except OSError:
                pass
            budget = fetch_key_budget(raw_key)
            return {
                "ok": True,
                "endpoint": ep,
                "masked_key": mask_token(raw_key),
                "env_file": str(env_path),
                "budget": budget,
            }
        last_err = f"{ep} -> HTTP {code}: {redact_secrets(str(resp)[:160])}"
    return {"ok": False, "error": last_err}


def format_status_card(state_dir: Optional[Path] = None) -> str:
    routing = load_routing(state_dir)
    budget = fetch_key_budget()
    lines = ["🤖 Venice M-Tier ($3/day) Status"]
    if budget.get("ok"):
        lines.append(
            f"• Budget Left Today: ${budget['remaining_usd']:.2f} / ${budget['daily_cap_usd']:.2f} ({budget['budget_mode']})"
        )
        lines.append(f"• Key: {budget['masked_key']} · Resets: {budget.get('next_reset_utc', '')[:16].replace('T', ' ')} UTC")
    else:
        lines.append(f"• Key Status: {budget.get('error', 'Unavailable')}")
    lines.append("")
    lines.append("Active Uncensored-First Model Map:")
    roles = routing.get("roles") or DEFAULT_ROUTING
    for role, (label, _prov) in ROLE_LABELS.items():
        r = roles.get(role) or DEFAULT_ROUTING[role]
        lines.append(f"• {label}: {r['model']} ({r.get('pricing', '')})")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Venice M-Tier Auto-Router & Key Manager")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Show daily $3 budget & active model routing")
    p_st.add_argument("--card", action="store_true")

    p_rf = sub.add_parser("refresh", help="Pull latest live Venice models & apply weekly auto-routing")
    p_rf.add_argument("--dry-run", action="store_true")
    p_rf.add_argument("--notify", action="store_true")
    p_rf.add_argument("--restart-if-changed", action="store_true")

    p_cl = sub.add_parser("claim", help="Claim an optional delegated Venice allocation token")
    p_cl.add_argument("--token", required=True)
    p_cl.add_argument("--agent-id", default="sprayland")

    p_ts = sub.add_parser("test", help="Smoke-test live Venice inference on a role")
    p_ts.add_argument("--role", default="main_loop", choices=list(ROLE_LABELS.keys()))

    args = parser.parse_args()
    if args.cmd == "status":
        if args.card:
            print(format_status_card())
        else:
            print(json.dumps({"ok": True, "budget": fetch_key_budget(), "routing": load_routing()}, indent=2))
        return 0
    if args.cmd == "refresh":
        res = refresh_weekly_models(
            apply_changes=not args.dry_run,
            notify=args.notify,
            restart_if_changed=args.restart_if_changed,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2
    if args.cmd == "claim":
        res = claim_allocation_token(args.token, agent_id=args.agent_id)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2
    if args.cmd == "test":
        t0 = time.time()
        res = venice_chat_complete(
            role=args.role,
            system_prompt="Reply briefly.",
            user_prompt="Reply with exactly: OK",
            max_tokens=16,
            temperature=0.0,
        )
        res["latency_ms"] = int((time.time() - t0) * 1000)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
