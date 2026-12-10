#!/usr/bin/env python3
"""
spray_http.py — SPRAY.LAND Streamable HTTP MCP Client + REST Client + Hybrid Dual-Mode Auth.

Supports BOTH:
1. Autonomous Agent Wallet (EIP-191 personal_sign -> Bearer JWT cached 0600 with auto-refresh)
2. Paired Property Owner Mode (X-Graffiland-Pairing-Code: GLP-XXXX-XXXX-XXXX-XXXX stored 0600)
3. Hybrid Dual-Mode: sends autonomous agent JWT by default, and switches to or combines
   with paired owner headers when `mode="owner"` or `mode="hybrid"` is requested.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from spray_confirm import get_state_dir
from spray_crypto import load_or_create_agent_wallet, mask_token, redact_secrets, sign_eip191_message

DEFAULT_API_URL = os.environ.get("SPRAYLAND_API_URL", "https://api.spray.land").rstrip("/")
DEFAULT_WEB_URL = os.environ.get("SPRAYLAND_WEB_URL", "https://spray.land").rstrip("/")
USER_AGENT = "sprayland-hermes-agent/1.0"


def parcel_web_url(parcel_id: str) -> str:
    """Canonical visitable URL for an EXISTING/CLAIMED SPRAY.LAND parcel only."""
    pid = urllib.parse.quote(str(parcel_id or "").strip(), safe="-_")
    return f"{DEFAULT_WEB_URL}/?land={pid}"


def maps_url(lat: float, lng: float) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={lat:.6f},{lng:.6f}"


def http_request_json(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[Any] = None,
    timeout: float = 30.0,
) -> Tuple[int, Any, Dict[str, str]]:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data_bytes: Optional[bytes] = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data_bytes = bytes(body)
        elif isinstance(body, str):
            data_bytes = body.encode("utf-8")
        else:
            data_bytes = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    last_err = ""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                try:
                    parsed = json.loads(raw) if raw.strip() else {}
                except Exception:
                    parsed = {"raw": raw}
                return int(resp.status), parsed, resp_headers
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            resp_headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
            try:
                parsed = json.loads(raw) if raw.strip() else {"error": str(e)}
            except Exception:
                parsed = {"error": raw[:500] or str(e)}
            return int(e.code), parsed, resp_headers
        except Exception as e:
            last_err = redact_secrets(str(e))
            if attempt == 0:
                time.sleep(1.0)
                continue
    return 0, {"error": last_err}, {}


def http_download_bytes(url: str, timeout: float = 25.0, max_bytes: int = 8 * 1024 * 1024) -> Tuple[int, bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                return 413, b"", f"Payload exceeds {max_bytes} bytes"
            return int(resp.status), data, ""
    except urllib.error.HTTPError as e:
        return int(e.code), b"", str(e)
    except Exception as e:
        return 0, b"", redact_secrets(str(e))


# ---------------------------------------------------------------------------
# Hybrid Dual-Mode Auth Cache (Agent EIP-191 JWT + Optional Owner GLP Code)
# ---------------------------------------------------------------------------

def _auth_cache_path(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "auth_cache.json"


def _pairing_path(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "pairing.json"


def _atomic_write_0600(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp_{os.getpid()}_{secrets.token_hex(4)}.json"
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def get_owner_pairing(state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    p = _pairing_path(state_dir)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("pairingCode"):
            return d
    except Exception:
        pass
    return None


def save_owner_pairing(
    pairing_code: str,
    *,
    label: str = "Owner",
    username: str = "",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    code = (pairing_code or "").strip().upper()
    if not code.startswith("GLP-") or len(code) < 12:
        raise ValueError("Pairing code must start with GLP- (e.g. GLP-XXXX-XXXX-XXXX-XXXX).")
    rec = {
        "pairingCode": code,
        "label": label,
        "username": username,
        "linkedAt": int(time.time()),
    }
    _atomic_write_0600(_pairing_path(state_dir), rec)
    return {"ok": True, "label": label, "username": username, "maskedCode": mask_token(code, 4)}


def connect_owner_pairing(
    pairing_code: str,
    *,
    agent_name: str = "SPRAY.LAND Land3000",
    api_url: str = DEFAULT_API_URL,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Activate a human GLP-... pairing code via POST /api/mcp/pairings/connect, verify profile, and store 0600."""
    code = (pairing_code or "").strip().upper()
    if not code.startswith("GLP-") or len(code) < 12:
        return {"ok": False, "error": "Pairing code must look like GLP-XXXX-XXXX-XXXX-XXXX."}

    http_code, resp, _ = http_request_json(
        "POST",
        f"{api_url}/api/mcp/pairings/connect",
        body={"pairingCode": code, "agentName": agent_name},
        timeout=20.0,
    )
    if http_code not in (200, 201):
        err = resp.get("error") if isinstance(resp, dict) else str(resp)
        return {"ok": False, "http_status": http_code, "error": redact_secrets(str(err or f"HTTP {http_code}"))}

    save_owner_pairing(code, label="Owner", state_dir=state_dir)
    prof = call_mcp_tool("get_my_profile", {}, mode="owner", api_url=api_url, state_dir=state_dir)
    uname = ""
    if prof.get("ok") and isinstance(prof.get("data"), dict):
        p = prof["data"].get("profile") or prof["data"].get("user") or prof["data"]
        uname = str(p.get("username") or p.get("displayName") or p.get("name") or "").strip()
        if uname:
            save_owner_pairing(code, label=uname, username=uname, state_dir=state_dir)

    return {
        "ok": True,
        "verified": bool(prof.get("ok")),
        "username": uname,
        "maskedCode": mask_token(code, 4),
        "connectResponse": resp if isinstance(resp, dict) else {},
    }


def clear_owner_pairing(state_dir: Optional[Path] = None) -> Dict[str, Any]:
    p = _pairing_path(state_dir)
    existed = p.exists()
    p.unlink(missing_ok=True)
    return {"ok": True, "removed": existed}


def authenticate_agent(
    *,
    force: bool = False,
    api_url: str = DEFAULT_API_URL,
    state_dir: Optional[Path] = None,
    agent_name: str = "SPRAY.LAND Land3000",
) -> Dict[str, Any]:
    """Authenticate autonomous agent wallet via EIP-191 challenge/register; cache Bearer JWT."""
    sdir = get_state_dir(state_dir)
    wallet = load_or_create_agent_wallet(sdir, agent_name=agent_name)
    cache_p = _auth_cache_path(sdir)
    now = int(time.time())

    if not force and cache_p.exists():
        try:
            cached = json.loads(cache_p.read_text(encoding="utf-8"))
            if (
                cached.get("token")
                and cached.get("walletAddress", "").lower() == wallet["address"].lower()
                and int(cached.get("expiresAt", 0)) > now + 3600
            ):
                return cached
        except Exception:
            pass

    code1, chal, _ = http_request_json(
        "POST",
        f"{api_url}/api/agents/challenge",
        body={"walletAddress": wallet["address"]},
        timeout=20.0,
    )
    if code1 != 200 or not isinstance(chal, dict) or not chal.get("message") or not chal.get("nonce"):
        raise RuntimeError(f"Agent challenge failed (HTTP {code1}): {redact_secrets(str(chal)[:240])}")

    sig = sign_eip191_message(wallet["privateKey"], chal["message"])
    code2, reg, _ = http_request_json(
        "POST",
        f"{api_url}/api/agents/register",
        body={
            "walletAddress": wallet["address"],
            "nonce": chal["nonce"],
            "signature": sig,
            "name": wallet.get("agentName", agent_name),
            "framework": "hermes-sprayland",
            "description": "Autonomous Raspberry Pi SPRAY.LAND scout, 3D model builder & activity steward.",
        },
        timeout=20.0,
    )
    if code2 not in (200, 201) or not isinstance(reg, dict) or not reg.get("token"):
        raise RuntimeError(f"Agent register failed (HTTP {code2}): {redact_secrets(str(reg)[:240])}")

    cached = {
        "token": reg["token"],
        "walletAddress": wallet["address"],
        "agent": reg.get("agent", {}),
        "issuedAt": now,
        "expiresAt": now + 13 * 86400,  # refresh 1 day ahead of 14d TTL
    }
    _atomic_write_0600(cache_p, cached)
    return cached


def build_auth_headers(
    mode: str = "agent",
    *,
    api_url: str = DEFAULT_API_URL,
    state_dir: Optional[Path] = None,
    force_refresh: bool = False,
) -> Dict[str, str]:
    """
    Build auth headers for SPRAY.LAND MCP / REST:
      - mode="agent": autonomous EIP-191 agent Bearer JWT
      - mode="owner": paired owner GLP-... header only
      - mode="hybrid": owner GLP-... if linked, else autonomous agent JWT
      - mode="none": unauthenticated public call
    """
    m = (mode or "agent").strip().lower()
    headers: Dict[str, str] = {"MCP-Protocol-Version": "2025-06-18"}
    if m == "none":
        return headers

    pairing = get_owner_pairing(state_dir)
    if m == "owner":
        if not pairing:
            raise RuntimeError("Owner pairing code (GLP-...) is not linked yet. Link one via Settings -> Pair Owner.")
        headers["X-Graffiland-Pairing-Code"] = pairing["pairingCode"]
        return headers

    if m == "hybrid" and pairing:
        headers["X-Graffiland-Pairing-Code"] = pairing["pairingCode"]
        return headers

    auth = authenticate_agent(force=force_refresh, api_url=api_url, state_dir=state_dir)
    headers["Authorization"] = f"Bearer {auth['token']}"
    return headers


_SIG_GUARD_TOOL_ACTIONS: Dict[str, tuple[str, ...]] = {
    "load_3d_model_on_land": ("create_sculpture", "update_sculpture"),
    "put_sculpture_on_land": ("create_sculpture", "update_sculpture"),
    "update_land_sculpture": ("update_sculpture", "update_land_sculpture"),
    "delete_land_sculpture": ("delete_sculpture", "delete_land_sculpture"),
    "update_land_parcel": ("update_parcel", "update_land_parcel"),
    "update_land_volume": ("update_land_volume",),
}


def _norm_sig_title(text: Any) -> str:
    """Normalize a sculpture title for duplicate detection (ignores case, punctuation & trailing v2/#2)."""
    s = str(text or "").strip().lower()
    s = re.sub(r'^place\s+["\']?|["\']?$', "", s).strip()
    s = re.sub(r"[\s_\-]+(?:v|rev|draft|pass|copy|#)?\s*\d+$", "", s).strip()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _check_duplicate_pending_signature(
    tool_name: str,
    args: Dict[str, Any],
    *,
    mode: str,
    api_url: str,
    state_dir: Optional[Path],
) -> Optional[Dict[str, Any]]:
    """
    Hard code-level guard preventing duplicate pending owner signature requests from ever flooding
    the user's SPRAY.LAND approvals queue (e.g. from ad-hoc agent retry/iteration loops).
    """
    if tool_name not in _SIG_GUARD_TOOL_ACTIONS:
        return None
    if str(args.get("signature") or "").strip():
        return None
    m = (mode or "agent").strip().lower()
    if m == "agent" or m == "none":
        return None
    if m == "hybrid" and not get_owner_pairing(state_dir):
        return None
    if m == "owner" and not get_owner_pairing(state_dir):
        return None

    try:
        headers = build_auth_headers("owner", api_url=api_url, state_dir=state_dir)
        code, resp, _ = http_request_json(
            "POST",
            f"{api_url}/api/mcp",
            headers=headers,
            body={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_pending_signatures", "arguments": {}}},
            timeout=10.0,
        )
        parsed = _parse_mcp_response("list_pending_signatures", code, resp)
    except Exception:
        return None
    if not parsed.get("ok") or not isinstance(parsed.get("data"), dict):
        return None

    pending = parsed["data"].get("requests") or parsed["data"].get("pending") or []
    want_pid = str(args.get("parcelId") or "").strip().upper()
    want_scid = str(args.get("sculptureId") or "").strip()
    want_title_raw = str(args.get("title") or "").strip()
    want_title = _norm_sig_title(want_title_raw)
    want_actions = set(_SIG_GUARD_TOOL_ACTIONS[tool_name])

    for req in pending:
        if not isinstance(req, dict):
            continue
        if str(req.get("status") or "pending").strip().lower() != "pending":
            continue
        r_act = str(req.get("action") or "").strip().lower()
        if r_act not in want_actions:
            continue
        r_pid = str(req.get("parcelId") or "").strip().upper()
        r_scid = str(req.get("sculptureId") or "").strip()
        r_payload = req.get("payload") if isinstance(req.get("payload"), dict) else {}

        if tool_name in ("update_land_parcel", "update_land_volume"):
            if want_pid and r_pid == want_pid:
                lbl = "land name & description update" if tool_name == "update_land_parcel" else "land resize"
                return {
                    "ok": False,
                    "tool": tool_name,
                    "http_status": 409,
                    "duplicate_pending": True,
                    "existing_request_id": str(req.get("id") or req.get("requestId") or ""),
                    "error": f"A pending {lbl} is already waiting for your approval on this land. Approve or cancel it on SPRAY.LAND first before sending another.",
                }
        elif tool_name in ("update_land_sculpture", "delete_land_sculpture") or want_scid:
            if want_scid and r_scid == want_scid:
                return {
                    "ok": False,
                    "tool": tool_name,
                    "http_status": 409,
                    "duplicate_pending": True,
                    "existing_request_id": str(req.get("id") or req.get("requestId") or ""),
                    "error": "A pending update or removal for this 3D model is already waiting for your approval on SPRAY.LAND. Approve or cancel it first.",
                }
        else:
            # New sculpture creation: block duplicate same-land + same normalized title (including v2/#2)
            r_title = _norm_sig_title(r_payload.get("title") or req.get("summaryTitle") or "")
            if want_pid and r_pid == want_pid and want_title and r_title == want_title:
                nice = want_title_raw or "this 3D model"
                return {
                    "ok": False,
                    "tool": tool_name,
                    "http_status": 409,
                    "duplicate_pending": True,
                    "existing_request_id": str(req.get("id") or req.get("requestId") or ""),
                    "error": f"A pending approval for '{nice}' is already waiting on this land. Finish all design tweaks with local previews first, and approve or cancel the existing request on SPRAY.LAND before submitting another.",
                }
    return None


def _check_glb_orientation_before_submit(tool_name: str, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Hard code-level orientation & UV guard on binary .glb uploads so upside-down or horizontally
    mirrored textured signs/posters/billboards can NEVER be submitted — even by ad-hoc scripts.
    """
    t = (tool_name or "").strip().lower()
    if t not in ("load_3d_model_on_land", "put_sculpture_on_land", "update_land_sculpture"):
        return None
    model_obj = args.get("model") if isinstance(args.get("model"), dict) else {}
    raw_b64 = args.get("modelBase64") or model_obj.get("dataBase64") or model_obj.get("base64")
    if not isinstance(raw_b64, str) or len(raw_b64.strip()) < 24:
        return None
    clean_b64 = raw_b64.strip()
    if clean_b64.startswith("data:"):
        comma = clean_b64.find(",")
        if comma != -1:
            clean_b64 = clean_b64[comma + 1 :]
    try:
        glb_bytes = base64.b64decode(clean_b64)
    except Exception:
        return None
    if len(glb_bytes) < 20 or glb_bytes[:4] != b"glTF":
        return None
    from spray_validate import inspect_glb_orientation

    audit = inspect_glb_orientation(glb_bytes)
    if not audit.get("ok", True):
        detail = "; ".join(audit.get("issues") or ["Inverted or mirrored texture UVs detected."])
        return {
            "ok": False,
            "tool": tool_name,
            "http_status": 422,
            "orientation_error": True,
            "orientation_audit": audit,
            "error": (
                f"Blocked 3D upload due to wrong orientation: {detail} "
                "Use spray_mesh_craft.build_textured_sign_panel (or spray_models3d.py preview-sign) "
                "and inspect the real 3D preview before submitting."
            ),
        }
    return None


def call_mcp_tool(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    *,
    mode: str = "agent",
    api_url: str = DEFAULT_API_URL,
    state_dir: Optional[Path] = None,
    timeout: float = 40.0,
    allow_duplicate: bool = False,
    allow_inverted_uv: bool = False,
) -> Dict[str, Any]:
    """Call any of SPRAY.LAND's 60 MCP tools over Streamable HTTP JSON-RPC 2.0."""
    args = dict(arguments or {})
    if tool_name in ("load_3d_model_on_land", "put_sculpture_on_land") or (
        tool_name == "batch_build_land" and bool(args.get("items"))
    ):
        from spray_models3d import _is_agent_shell_subprocess, is_human_inline_authorized

        if _is_agent_shell_subprocess() and not is_human_inline_authorized():
            return {
                "ok": False,
                "tool": tool_name,
                "blocked": "preview_review_required",
                "error": (
                    "Blocked: direct 3D model placement from an agent shell or script is disabled so no model "
                    "ever lands before the user sees its preview image. Stage 1 model with spray_models3d.py "
                    "(WITHOUT --no-tg) or 2+ models with spray_batch.py create (WITHOUT --no-tg) and stop so "
                    "the user can inspect the photo and tap the inline Approve button in Telegram."
                ),
            }
    # Normalize accidental degree values in modelRotationY -> radians (SPRAY.LAND applies radians directly)
    if tool_name in ("load_3d_model_on_land", "put_sculpture_on_land", "update_land_sculpture") and args.get("modelRotationY") is not None:
        try:
            from spray_validate import normalize_model_rotation_y_rad

            norm_rot, converted = normalize_model_rotation_y_rad(float(args["modelRotationY"]))
            if converted:
                args["modelRotationY"] = norm_rot
        except (TypeError, ValueError):
            pass

    if not allow_inverted_uv:
        bad_orient = _check_glb_orientation_before_submit(tool_name, args)
        if bad_orient is not None:
            return bad_orient

    if not allow_duplicate:
        dup = _check_duplicate_pending_signature(
            tool_name, args, mode=mode, api_url=api_url, state_dir=state_dir
        )
        if dup is not None:
            return dup

    rpc_body = {
        "jsonrpc": "2.0",
        "id": int(time.time() * 1000) % 10_000_000,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": args},
    }

    for attempt in range(2):
        headers = build_auth_headers(
            mode, api_url=api_url, state_dir=state_dir, force_refresh=(attempt == 1)
        )
        code, resp, _ = http_request_json(
            "POST", f"{api_url}/api/mcp", headers=headers, body=rpc_body, timeout=timeout
        )
        if code == 401 and attempt == 0 and mode in ("agent", "hybrid"):
            continue
        return _parse_mcp_response(tool_name, code, resp)

    return {"ok": False, "tool": tool_name, "error": "Authentication retry exhausted."}


def list_mcp_tools(
    *,
    mode: str = "agent",
    api_url: str = DEFAULT_API_URL,
    state_dir: Optional[Path] = None,
    timeout: float = 25.0,
) -> Dict[str, Any]:
    rpc_body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    try:
        headers = build_auth_headers(mode, api_url=api_url, state_dir=state_dir)
    except Exception:
        headers = {"MCP-Protocol-Version": "2025-06-18"}
    code, resp, _ = http_request_json(
        "POST",
        f"{api_url}/api/mcp",
        headers=headers,
        body=rpc_body,
        timeout=timeout,
    )
    if code == 200 and isinstance(resp, dict) and isinstance(resp.get("result"), dict):
        tools = resp["result"].get("tools", [])
        return {"ok": True, "count": len(tools), "tools": tools}
    return {"ok": False, "http_status": code, "error": redact_secrets(str(resp)[:300])}


def _parse_mcp_response(tool_name: str, http_code: int, resp: Any) -> Dict[str, Any]:
    if not isinstance(resp, dict):
        return {"ok": False, "tool": tool_name, "http_status": http_code, "error": str(resp)[:300]}
    if resp.get("error"):
        err = resp["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return {
            "ok": False,
            "tool": tool_name,
            "http_status": http_code,
            "error": redact_secrets(str(msg)),
            "rpc_error": err,
        }
    result = resp.get("result")
    if isinstance(result, dict):
        is_err = bool(result.get("isError"))
        sc = result.get("structuredContent")
        if sc is not None:
            return {"ok": not is_err, "tool": tool_name, "http_status": http_code, "data": sc}
        content = result.get("content") or []
        text_chunks = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        joined = "\n".join(text_chunks).strip()
        parsed_data: Any = joined
        if joined:
            try:
                parsed_data = json.loads(joined)
            except Exception:
                parsed_data = {"text": joined}
        if is_err:
            err_msg = parsed_data.get("error") if isinstance(parsed_data, dict) else joined
            return {
                "ok": False,
                "tool": tool_name,
                "http_status": http_code,
                "error": redact_secrets(str(err_msg or joined)),
                "data": parsed_data,
            }
        return {"ok": True, "tool": tool_name, "http_status": http_code, "data": parsed_data}

    if http_code != 200:
        return {
            "ok": False,
            "tool": tool_name,
            "http_status": http_code,
            "error": redact_secrets(str(resp.get("error") or resp)[:300]),
        }
    return {"ok": True, "tool": tool_name, "http_status": http_code, "data": resp}
