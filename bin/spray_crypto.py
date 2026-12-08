#!/usr/bin/env python3
"""
spray_crypto.py — Pure-Python EVM secp256k1 + Keccak-256 + EIP-191 Personal Sign
+ Self-Custody Agent Wallet Vault (0600) + Secret Redaction.

Zero external crypto library requirements so SPRAY.LAND autonomous agent login
runs identically on Windows, macOS, and aarch64 Raspberry Pi.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

# ---------------------------------------------------------------------------
# Pure-Python Keccak-256 (Ethereum original Keccak padding 0x01, NOT SHA3-256)
# ---------------------------------------------------------------------------

_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
]

_RHO = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14],
]

_MASK64 = (1 << 64) - 1


def _rol64(val: int, shift: int) -> int:
    return ((val << shift) | (val >> (64 - shift))) & _MASK64


def _keccak_f1600(state: list[int]) -> list[int]:
    a = [[state[x + 5 * y] for y in range(5)] for x in range(5)]
    for rc in _RC:
        c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol64(c[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            for y in range(5):
                a[x][y] ^= d[x]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rol64(a[x][y], _RHO[x][y])
        for x in range(5):
            for y in range(5):
                a[x][y] = b[x][y] ^ ((~b[(x + 1) % 5][y] & _MASK64) & b[(x + 2) % 5][y])
        a[0][0] ^= rc
    out = [0] * 25
    for x in range(5):
        for y in range(5):
            out[x + 5 * y] = a[x][y]
    return out


def keccak256(data: bytes) -> bytes:
    """Compute Ethereum Keccak-256 digest (rate=136 bytes, capacity=64 bytes)."""
    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    while len(padded) % rate != 0:
        padded.append(0x00)
    padded[-1] |= 0x80

    state = [0] * 25
    for offset in range(0, len(padded), rate):
        block = padded[offset : offset + rate]
        for i in range(rate // 8):
            lane = int.from_bytes(block[i * 8 : (i + 1) * 8], "little")
            state[i] ^= lane
        state = _keccak_f1600(state)

    out = bytearray()
    for i in range(4):
        out.extend(state[i].to_bytes(8, "little"))
    return bytes(out)


# ---------------------------------------------------------------------------
# Pure-Python secp256k1 + RFC 6979 Deterministic ECDSA + EIP-191 personal_sign
# ---------------------------------------------------------------------------

_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
_GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8
_G = (_GX, _GY)


def _point_add(
    p1: Optional[Tuple[int, int]], p2: Optional[Tuple[int, int]]
) -> Optional[Tuple[int, int]]:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % _P == 0:
            return None
        lam = (3 * x1 * x1) * pow(2 * y1, _P - 2, _P) % _P
    else:
        lam = (y2 - y1) * pow(x2 - x1, _P - 2, _P) % _P
    x3 = (lam * lam - x1 - x2) % _P
    y3 = (lam * (x1 - x3) - y1) % _P
    return (x3, y3)


def _point_mul(k: int, p: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
    result: Optional[Tuple[int, int]] = None
    addend = p
    n = k % _N
    while n > 0:
        if n & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        n >>= 1
    return result


def _strip_0x(s: str) -> str:
    return s[2:] if s.startswith(("0x", "0X")) else s


def to_checksum_address(addr_hex: str) -> str:
    clean = _strip_0x(addr_hex.lower())
    if len(clean) != 40 or not all(c in "0123456789abcdef" for c in clean):
        raise ValueError(f"Invalid EVM address: {addr_hex}")
    digest = keccak256(clean.encode("ascii")).hex()
    chars = []
    for ch, dch in zip(clean, digest):
        if ch in "abcdef" and int(dch, 16) >= 8:
            chars.append(ch.upper())
        else:
            chars.append(ch)
    return "0x" + "".join(chars)


def private_key_to_address(privkey_hex: str) -> str:
    priv_int = int(_strip_0x(privkey_hex), 16)
    if not (1 <= priv_int < _N):
        raise ValueError("Private key out of secp256k1 scalar range")
    pt = _point_mul(priv_int, _G)
    assert pt is not None
    pub_bytes = pt[0].to_bytes(32, "big") + pt[1].to_bytes(32, "big")
    raw_addr = keccak256(pub_bytes)[-20:].hex()
    return to_checksum_address(raw_addr)


def generate_evm_wallet() -> Dict[str, str]:
    while True:
        raw = secrets.token_bytes(32)
        val = int.from_bytes(raw, "big")
        if 1 <= val < _N:
            priv_hex = "0x" + raw.hex()
            return {
                "privateKey": priv_hex,
                "address": private_key_to_address(priv_hex),
            }


def _rfc6979_k(priv_int: int, msg_hash: bytes) -> int:
    """RFC 6979 deterministic nonce generation with HMAC-SHA256."""
    x = priv_int.to_bytes(32, "big")
    h1 = (int.from_bytes(msg_hash, "big") % _N).to_bytes(32, "big")
    v = b"\x01" * 32
    k = b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        cand = int.from_bytes(v, "big")
        if 1 <= cand < _N:
            return cand
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_digest_recoverable(privkey_hex: str, msg_hash: bytes) -> str:
    """Sign a 32-byte digest with low-S canonical ECDSA, returning 65-byte 0x hex (r||s||v)."""
    if len(msg_hash) != 32:
        raise ValueError("Digest must be 32 bytes")
    priv_int = int(_strip_0x(privkey_hex), 16)
    z = int.from_bytes(msg_hash, "big")
    k = _rfc6979_k(priv_int, msg_hash)
    pt = _point_mul(k, _G)
    assert pt is not None
    rx, ry = pt
    r = rx % _N
    if r == 0:
        raise RuntimeError("Degenerate signature r=0")
    s = (pow(k, _N - 2, _N) * (z + r * priv_int)) % _N
    if s == 0:
        raise RuntimeError("Degenerate signature s=0")
    rec_id = (ry & 1) | (2 if rx >= _N else 0)
    if s > _N // 2:
        s = _N - s
        rec_id ^= 1
    v = 27 + rec_id
    sig = r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([v])
    return "0x" + sig.hex()


def eip191_hash_message(message: str | bytes) -> bytes:
    raw = message.encode("utf-8") if isinstance(message, str) else bytes(message)
    prefix = f"\x19Ethereum Signed Message:\n{len(raw)}".encode("ascii")
    return keccak256(prefix + raw)


def sign_eip191_message(privkey_hex: str, message: str | bytes) -> str:
    """Sign an EIP-191 personal_sign message matching ethers.Wallet.signMessage byte-for-byte."""
    return sign_digest_recoverable(privkey_hex, eip191_hash_message(message))


# ---------------------------------------------------------------------------
# Secret Redaction & Self-Custody Agent Wallet Storage (0600)
# ---------------------------------------------------------------------------

_SECRET_PATTERNS = [
    re.compile(r"VENICE_[A-Z0-9_]+_[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\b\d{8,12}:AA[A-Za-z0-9_\-]{25,}\b"),
    re.compile(r"\bGLP-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}\b"),
    re.compile(r"\bvclm_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bspst_[A-Za-z0-9_\-]{18,}\b"),
    re.compile(r"\bspl1_[A-Za-z0-9_\-\.]{16,}\b"),
    re.compile(r"(?i)(private[_-]?key[\"'\s:=]+)(0x)?[0-9a-f]{64}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{12,}\.[A-Za-z0-9_\-]{12,}\.[A-Za-z0-9_\-]{12,}\b"),
]


def redact_secrets(text: str) -> str:
    out = str(text or "")
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def mask_token(val: str, keep: int = 6) -> str:
    s = (val or "").strip()
    if len(s) <= keep + 4:
        return "***"
    return f"***{s[-keep:]}"


def get_wallet_path(state_dir: Path) -> Path:
    return state_dir / "wallet.json"


def load_or_create_agent_wallet(
    state_dir: Path, agent_name: str = "SPRAY.LAND Land3000"
) -> Dict[str, Any]:
    """Load existing 0600 autonomous EVM wallet or create one atomically."""
    state_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(state_dir, 0o700)
    except OSError:
        pass

    wpath = get_wallet_path(state_dir)
    if wpath.exists():
        data = json.loads(wpath.read_text(encoding="utf-8"))
        if data.get("privateKey") and data.get("address"):
            return data

    fresh = generate_evm_wallet()
    rec = {
        "address": fresh["address"],
        "privateKey": fresh["privateKey"],
        "agentName": agent_name,
        "framework": "hermes-sprayland",
        "createdAt": int(time.time()),
    }
    tmp = wpath.parent / f".wallet_tmp_{os.getpid()}_{secrets.token_hex(4)}.json"
    tmp.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, wpath)
    try:
        os.chmod(wpath, 0o600)
    except OSError:
        pass
    return rec
