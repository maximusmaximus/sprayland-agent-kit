#!/usr/bin/env python3
"""
spray_confirm.py — Durable State Directory & Single-Use Cryptographic HMAC Gates (`spl1_...`).

Every irreversible or placement mutation (claiming land, placing a previewed 3D model,
editing/erasing land, marketplace/deed transfers, DAO proposals/votes) mints a single-use
HMAC token bound to `{op, target, params_sha256}` so nothing executes without approval.
Also signs durable resume queue records (fail-closed on tampering).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

DEFAULT_TOKEN_TTL_S = 900  # 15 minutes for immediate confirmations
PREVIEW_TOKEN_TTL_S = 7 * 86400  # 7 days for 3D visual preview drafts on mobile Telegram


def get_state_dir(override: Optional[str | Path] = None) -> Path:
    raw = override or os.environ.get("SPRAYLAND_STATE_DIR")
    p = Path(raw).expanduser() if raw else (Path.home() / ".sprayland")
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    return p


def _secret_file(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "confirm_secret.hex"


def _load_or_create_secret(state_dir: Optional[Path] = None) -> bytes:
    sf = _secret_file(state_dir)
    if sf.exists():
        raw = sf.read_text(encoding="utf-8").strip()
        if len(raw) >= 64:
            return bytes.fromhex(raw[:64])
    key = secrets.token_bytes(32)
    tmp = sf.parent / f".sec_{os.getpid()}_{secrets.token_hex(4)}"
    tmp.write_text(key.hex() + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, sf)
    try:
        os.chmod(sf, 0o600)
    except OSError:
        pass
    return key


def _tokens_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "confirm_tokens"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def canonical_params_hash(params: Any) -> str:
    blob = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def canonical_binding(op: str, target: str, params: Any) -> Dict[str, str]:
    return {
        "op": str(op).strip(),
        "target": str(target).strip(),
        "params_sha256": canonical_params_hash(params),
    }


def _sign_payload(secret: bytes, payload: Dict[str, Any]) -> str:
    msg = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def mint_token(
    op: str,
    target: str,
    params: Any,
    *,
    ttl_s: int = DEFAULT_TOKEN_TTL_S,
    metadata: Optional[Dict[str, Any]] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    sdir = get_state_dir(state_dir)
    secret = _load_or_create_secret(sdir)
    nonce = secrets.token_hex(8)
    now = int(time.time())
    exp = now + int(ttl_s)
    binding = canonical_binding(op, target, params)
    sig = _sign_payload(secret, {"nonce": nonce, "exp": exp, **binding})
    token = f"spl1_{nonce}_{sig[:24]}"

    rec = {
        "token": token,
        "nonce": nonce,
        "created_at": now,
        "expires_at": exp,
        "consumed": False,
        "binding": binding,
        "sig": sig,
        "metadata": metadata or {},
    }
    tpath = _tokens_dir(sdir) / f"{nonce}.json"
    tpath.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tpath, 0o600)
    except OSError:
        pass
    _prune_expired_tokens(sdir)
    return {
        "token": token,
        "expires_at": exp,
        "ttl_s": int(ttl_s),
        "binding": binding,
    }


def verify_and_consume(
    token: str,
    op: str,
    target: str,
    params: Any,
    *,
    state_dir: Optional[Path] = None,
    peek_only: bool = False,
) -> Tuple[bool, str, Dict[str, Any]]:
    sdir = get_state_dir(state_dir)
    tok = (token or "").strip()
    if not tok.startswith("spl1_"):
        return False, "Invalid approval token format (expected spl1_...).", {}
    parts = tok.split("_")
    if len(parts) != 3:
        return False, "Malformed approval token.", {}
    nonce = parts[1]
    tpath = _tokens_dir(sdir) / f"{nonce}.json"
    if not tpath.exists():
        return False, "Approval token not found or expired. Re-run preview/dry-run.", {}

    try:
        rec = json.loads(tpath.read_text(encoding="utf-8"))
    except Exception:
        return False, "Corrupted approval token record.", {}

    if rec.get("consumed"):
        return False, "Approval token was already used.", {}
    if int(time.time()) > int(rec.get("expires_at", 0)):
        return False, "Approval token expired. Generate a fresh preview/dry-run.", {}

    secret = _load_or_create_secret(sdir)
    expected_binding = canonical_binding(op, target, params)
    expected_sig = _sign_payload(
        secret,
        {"nonce": nonce, "exp": int(rec["expires_at"]), **expected_binding},
    )
    if not hmac.compare_digest(str(rec.get("sig", "")), expected_sig):
        return False, "Approval token does not match the requested parameters.", {}
    if not hmac.compare_digest(tok, f"spl1_{nonce}_{expected_sig[:24]}"):
        return False, "Approval token signature mismatch.", {}

    if not peek_only:
        rec["consumed"] = True
        rec["consumed_at"] = int(time.time())
        tpath.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return True, "OK", rec.get("metadata", {})


def load_token_metadata(token: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    tok = (token or "").strip()
    if not tok.startswith("spl1_"):
        return None
    parts = tok.split("_")
    if len(parts) != 3:
        return None
    tpath = _tokens_dir(state_dir) / f"{parts[1]}.json"
    if not tpath.exists():
        return None
    try:
        rec = json.loads(tpath.read_text(encoding="utf-8"))
    except Exception:
        return None
    if rec.get("token") != tok:
        return None
    return rec


def _prune_expired_tokens(state_dir: Path) -> None:
    now = int(time.time())
    tdir = _tokens_dir(state_dir)
    for f in tdir.glob("*.json"):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
            if now > int(rec.get("expires_at", 0)) + 3600:
                f.unlink(missing_ok=True)
        except Exception:
            continue


def sign_resume_record(record: Dict[str, Any], state_dir: Optional[Path] = None) -> str:
    secret = _load_or_create_secret(state_dir)
    clean = {k: v for k, v in record.items() if k != "hmac_sig"}
    return _sign_payload(secret, clean)


def verify_resume_record(record: Dict[str, Any], state_dir: Optional[Path] = None) -> bool:
    sig = str(record.get("hmac_sig") or "")
    if not sig:
        return False
    expected = sign_resume_record(record, state_dir)
    return hmac.compare_digest(sig, expected)
