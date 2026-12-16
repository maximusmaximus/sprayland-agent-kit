#!/usr/bin/env python3
"""
spray_validate.py — SPRAY.LAND Submission Policy Sanitizer & Self-Healing Retry Loop.

Mirrors SPRAY.LAND's exact backend validation rules (`shared/constants.mjs`,
`shared/textGuard.mjs`, `server/services/moderation.mjs`) BEFORE every submission AND
automatically catches & repairs recoverable 400/409 validation rejections on submit:
  - Title: single-line, 3..48 chars, no URLs/domains/prohibited terms/Zalgo/repeat floods
  - Description: 10..240 chars, <= 45 words, no URLs/domains/prohibited terms
  - Land Name (`customName`): single-line, 3..48 chars, no reserved/impersonation prefixes
  - 3D Placement 409 Bounds (`maxSafeScale`): auto-scales to 96% of maxSafeScale & retries
  - 3D Placement 409 Overlap: shifts anchorOffset smoothly to a nearby open spot & retries
  - 409 Revision (`expectedRev`): clears stale rev and retries cleanly
"""

from __future__ import annotations

import copy
import json
import math
import re
import struct
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

TITLE_MIN = 3
TITLE_MAX = 48
DESC_MIN = 10
DESC_MAX = 240
DESC_MAX_WORDS = 45
LAND_NAME_MIN = 3
LAND_NAME_MAX = 48

_SCHEME_OR_INVITE_RE = re.compile(
    r"(?:https?://|ftp://|www\.|t\.me/|telegram\.me/|discord\.gg/|discord\.com/invite/|wa\.me/|bit\.ly/|tinyurl\.com/|linktr\.ee/|rb\.gy/|cutt\.ly/)\S*",
    re.IGNORECASE,
)

# Mirrors shared/textGuard.mjs BARE_URL_RE
_BARE_DOMAIN_RE = re.compile(
    r"(?<![a-zA-Z0-9._-])(?:[a-z0-9](?:[a-z0-9-]{0,40}[a-z0-9])?\.)+"
    r"(?:com|net|org|io|xyz|gg|me|co|ru|cn|tk|ml|ga|cf|gq|top|click|link|vip|shop|online|site|club|icu|pro|app|dev|ai|eth|sol|crypto|wallet|finance|exchange|trade|win|bet|casino|surf|buzz|lol|cc|to|ly|vc|sh|tv|info|biz|us|uk|de|fr|es|jp|kr|in|br|ca|au)"
    r"(?:/[^\s]*)?",
    re.IGNORECASE,
)

_PROHIBITED_TERMS = (
    "airdrop",
    "free crypto",
    "seed phrase",
    "private key",
    "nazi",
    "swastika",
    "kill yourself",
    "doxx",
)

_IMPERSONATION_PREFIXES = (
    "security team",
    "administrator",
    "moderator",
    "official",
    "helpdesk",
    "support",
    "system",
    "admin",
    "staff",
)

_BRAND_TERMS = ("spray.land", "sprayland", "graffiland")

_INVISIBLE_CPS = {
    0x00AD, 0x034F, 0x061C, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180E,
    0x200B, 0x200C, 0x200E, 0x200F, 0x3164, 0xFEFF, 0xFFA0,
}


def _strip_invisible_and_control(raw: str, *, single_line: bool) -> str:
    norm = unicodedata.normalize("NFKC", str(raw or ""))
    out_chars: List[str] = []
    comb_run = 0
    for ch in norm:
        cp = ord(ch)
        if cp in _INVISIBLE_CPS or (0x202A <= cp <= 0x202E) or (0x2060 <= cp <= 0x206F) or (0xFE00 <= cp <= 0xFE0D):
            continue
        if cp in (10, 13):
            out_chars.append(" " if single_line else "\n")
            comb_run = 0
            continue
        if cp == 9:
            out_chars.append(" ")
            comb_run = 0
            continue
        if cp < 32 or cp == 127:
            continue
        if unicodedata.category(ch).startswith("M"):
            comb_run += 1
            if comb_run <= 2:
                out_chars.append(ch)
            continue
        comb_run = 0
        out_chars.append(ch)
    s = "".join(out_chars)
    if single_line:
        s = re.sub(r"\s+", " ", s)
    else:
        s = re.sub(r"\n{3,}", "\n\n", s)
        s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def _collapse_char_flood(s: str, max_repeat: int = 5) -> str:
    if not s:
        return ""
    out: List[str] = []
    prev = ""
    run = 0
    for ch in s:
        if ch == prev and not ch.isspace():
            run += 1
            if run <= max_repeat:
                out.append(ch)
        else:
            prev = ch
            run = 1
            out.append(ch)
    return "".join(out)


def _strip_disallowed_urls_and_terms(s: str, *, allow_urls: bool = False) -> str:
    out = s
    if not allow_urls:
        out = _SCHEME_OR_INVITE_RE.sub("", out)
        out = _BARE_DOMAIN_RE.sub("", out)
    for term in _PROHIBITED_TERMS:
        out = re.sub(re.escape(term), "", out, flags=re.IGNORECASE)
    out = re.sub(r"\s{2,}", " ", out).lstrip(" -|,:;.").rstrip(" -|,:;")
    return out


def _trim_to_limits(s: str, *, max_len: int, max_words: int = 0) -> str:
    out = s.strip()
    if max_words > 0:
        words = out.split()
        if len(words) > max_words:
            out = " ".join(words[:max_words])
    if max_len > 0 and len(out) > max_len:
        if max_len <= 4:
            out = out[:max_len]
        else:
            # Use plain ASCII "..." (never Unicode "…" which NFKC expands from 1 -> 3 chars!)
            cut = out[: max_len - 3]
            sp = cut.rfind(" ")
            if sp >= int((max_len - 3) * 0.6):
                cut = cut[:sp]
            out = cut.rstrip(" ,;:-.") + "..."
            if len(out) > max_len:
                out = out[:max_len]
    return out.strip()


def sanitize_title(
    raw: str,
    *,
    fallback: str = "Custom 3D Sculpture",
    min_len: int = TITLE_MIN,
    max_len: int = TITLE_MAX,
) -> str:
    s = _strip_invisible_and_control(raw, single_line=True)
    s = _collapse_char_flood(s, max_repeat=5)
    s = _strip_disallowed_urls_and_terms(s, allow_urls=False)
    s = _trim_to_limits(s, max_len=max_len)
    if len(s) < min_len:
        s = _trim_to_limits(fallback, max_len=max_len)
    return s


def sanitize_description(
    raw: str,
    *,
    fallback: str = "Custom 3D artwork crafted for AR display.",
    min_len: int = DESC_MIN,
    max_len: int = DESC_MAX,
    max_words: int = DESC_MAX_WORDS,
) -> str:
    s = _strip_invisible_and_control(raw, single_line=False)
    s = _collapse_char_flood(s, max_repeat=5)
    s = _strip_disallowed_urls_and_terms(s, allow_urls=False)
    # Avoid brand/domain-looking tokens inside public descriptions when unnecessary
    s = _trim_to_limits(s, max_len=max_len, max_words=max_words)
    if len(s) < min_len:
        base = (f"{s} — {fallback}".strip(" —")) if s else fallback
        s = _trim_to_limits(base, max_len=max_len, max_words=max_words)
    return s


def sanitize_land_name(
    raw: str,
    *,
    fallback: str = "Open Community Plaza",
    min_len: int = LAND_NAME_MIN,
    max_len: int = LAND_NAME_MAX,
) -> str:
    s = sanitize_title(raw, fallback=fallback, min_len=1, max_len=max_len * 2)
    for b in _BRAND_TERMS:
        s = re.sub(re.escape(b), "", s, flags=re.IGNORECASE)
    low = s.lower().strip()
    for pref in _IMPERSONATION_PREFIXES:
        if low == pref or low.startswith(pref + " "):
            s = s[len(pref) :].strip(" -:|")
            low = s.lower().strip()
    s = re.sub(r"\s{2,}", " ", s).strip()
    s = _trim_to_limits(s, max_len=max_len)
    if len(s) < min_len:
        s = _trim_to_limits(fallback, max_len=max_len)
    return s


def sanitize_mcp_submission_args(tool_name: str, args: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """
    Pre-flight normalize outgoing SPRAY.LAND submission arguments so they comply with
    SPRAY.LAND's exact title, description, land-name, and word-count policies BEFORE submit.
    """
    out = copy.deepcopy(args or {})
    notes: List[str] = []
    t = (tool_name or "").strip().lower()

    if t in ("load_3d_model_on_land", "put_sculpture_on_land", "update_land_sculpture", "create_art_quest", "publish_activity_on_land"):
        if "title" in out:
            old_t = str(out.get("title") or "")
            new_t = sanitize_title(old_t, fallback="Custom 3D Sculpture", max_len=TITLE_MAX)
            if new_t != old_t:
                out["title"] = new_t
                notes.append(f"Normalized title ({len(old_t)}->{len(new_t)} chars)")
        if "description" in out:
            old_d = str(out.get("description") or "")
            new_d = sanitize_description(old_d, fallback="Custom 3D sculpture ready for AR viewing.", max_len=DESC_MAX, max_words=DESC_MAX_WORDS)
            if new_d != old_d:
                out["description"] = new_d
                notes.append(f"Normalized description ({len(old_d)}->{len(new_d)} chars)")
        if "prompt" in out and t == "create_art_quest":
            old_p = str(out.get("prompt") or "")
            new_p = sanitize_description(old_p, fallback="Visit in AR and contribute art to awaken this Land.", max_len=DESC_MAX, max_words=DESC_MAX_WORDS)
            if new_p != old_p:
                out["prompt"] = new_p
                notes.append(f"Normalized quest prompt ({len(old_p)}->{len(new_p)} chars)")
        if "modelRotationY" in out and out["modelRotationY"] is not None:
            try:
                raw_rot = float(out["modelRotationY"])
                norm_rot, converted = normalize_model_rotation_y_rad(raw_rot)
                if converted:
                    out["modelRotationY"] = norm_rot
                    notes.append(f"Converted modelRotationY {raw_rot:g} deg -> {norm_rot:g} rad")
            except (TypeError, ValueError):
                pass

    if t in ("claim_land", "update_land_settings"):
        if "customName" in out and out["customName"]:
            old_n = str(out["customName"])
            new_n = sanitize_land_name(old_n)
            if new_n != old_n:
                out["customName"] = new_n
                notes.append(f"Normalized land name -> '{new_n}'")
        if "description" in out and out["description"]:
            old_d = str(out["description"])
            new_d = sanitize_description(old_d, max_len=DESC_MAX, max_words=DESC_MAX_WORDS)
            if new_d != old_d:
                out["description"] = new_d
                notes.append(f"Normalized land description ({len(old_d)}->{len(new_d)} chars)")

    return out, notes


def _extract_max_safe_scale(res: Dict[str, Any]) -> Optional[float]:
    for container in (res, res.get("data"), (res.get("rpc_error") or {}).get("data")):
        if isinstance(container, dict):
            ms = container.get("maxSafeScale")
            if isinstance(ms, (int, float)) and ms > 0:
                return float(ms)
            lf = container.get("landFit")
            if isinstance(lf, dict) and isinstance(lf.get("maxSafeScale"), (int, float)) and lf["maxSafeScale"] > 0:
                return float(lf["maxSafeScale"])
    err = str(res.get("error") or "")
    m = re.search(r"maxSafeScale[\"']?\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)", err)
    if m:
        val = float(m.group(1))
        if val > 0:
            return val
    return None


def _self_heal_args_from_error(
    tool_name: str,
    args: Dict[str, Any],
    res: Dict[str, Any],
    attempt: int,
    *,
    base_anchor: Optional[Dict[str, Any]] = None,
    overlap_attempt: Optional[int] = None,
) -> Tuple[bool, Dict[str, Any], str]:
    """
    Inspect a failed SPRAY.LAND submission response and repair recoverable policy/bounds errors.
    Returns (changed, updated_args, note).
    """
    err = str(res.get("error") or "")
    low = err.lower()
    updated = copy.deepcopy(args)

    # 1. Description length / word-count / required rules
    m_desc_len = re.search(r"description\s+must\s+be\s+(\d+)\s+characters?\s+or\s+fewer", low)
    if m_desc_len and "description" in updated:
        lim = max(20, int(m_desc_len.group(1)))
        new_d = sanitize_description(str(updated["description"]), max_len=lim, max_words=DESC_MAX_WORDS)
        if new_d != updated["description"]:
            updated["description"] = new_d
            return True, updated, f"Trimmed description to <= {lim} chars"

    m_desc_words = re.search(r"description\s+cannot\s+exceed\s+(\d+)\s+words", low)
    if m_desc_words and "description" in updated:
        wlim = max(5, int(m_desc_words.group(1)))
        new_d = sanitize_description(str(updated["description"]), max_len=DESC_MAX, max_words=wlim)
        if new_d != updated["description"]:
            updated["description"] = new_d
            return True, updated, f"Trimmed description to <= {wlim} words"

    if "description" in low and ("between" in low or "required" in low):
        new_d = sanitize_description(str(updated.get("description") or ""), max_len=DESC_MAX, max_words=DESC_MAX_WORDS)
        if new_d != updated.get("description"):
            updated["description"] = new_d
            return True, updated, "Normalized description into required 10–240 char range"

    # 2. Title length / single-line / required rules
    m_title_len = re.search(r"(?:land\s+)?title\s+must\s+be\s+(\d+)\s+characters?\s+or\s+fewer", low)
    if m_title_len:
        lim = max(12, int(m_title_len.group(1)))
        key = "customName" if "customName" in updated and "title" not in updated else "title"
        if key in updated:
            new_t = sanitize_title(str(updated[key]), max_len=lim)
            if new_t != updated[key]:
                updated[key] = new_t
                return True, updated, f"Trimmed {key} to <= {lim} chars"

    if "title" in low and ("single line" in low or "between" in low or "required" in low):
        if "title" in updated:
            new_t = sanitize_title(str(updated["title"]), max_len=TITLE_MAX)
            if new_t != updated["title"]:
                updated["title"] = new_t
                return True, updated, "Normalized title to single line (3–48 chars)"

    # 3. External link / bare domain / prohibited phrase rejection
    m_dom = re.search(r'["\']([^"\']{2,64})["\']', err)
    if ("external links" in low or "not allowed in public fields" in low or "restricted phrase" in low):
        bad_tok = m_dom.group(1) if m_dom else ""
        changed = False
        for fld in ("title", "description", "customName", "prompt"):
            if fld in updated and isinstance(updated[fld], str):
                cur = updated[fld]
                nxt = cur.replace(bad_tok, "") if bad_tok else cur
                nxt = sanitize_title(nxt) if fld in ("title", "customName") else sanitize_description(nxt)
                if nxt != cur:
                    updated[fld] = nxt
                    changed = True
        if changed:
            return True, updated, f"Removed disallowed link/phrase ({bad_tok or 'policy term'})"

    # 4. Impersonation / reserved prefix on land name or title
    if "reserved" in low or "impersonate" in low:
        for fld in ("customName", "title"):
            if fld in updated and isinstance(updated[fld], str):
                nxt = sanitize_land_name(updated[fld])
                if nxt != updated[fld]:
                    updated[fld] = nxt
                    return True, updated, f"Removed reserved/impersonation prefix from {fld}"

    # 5. 409 Bounds / Scale Exceeded -> auto-fit to 96% of maxSafeScale
    max_safe = _extract_max_safe_scale(res)
    if max_safe is not None and tool_name in ("load_3d_model_on_land", "put_sculpture_on_land", "update_land_sculpture"):
        cur_scale = float(updated.get("modelScale") or 1.0)
        safe_scale = max(0.05, round(max_safe * 0.96, 3))
        if safe_scale < cur_scale - 1e-4:
            updated["modelScale"] = safe_scale
            return True, updated, f"Auto-scaled modelScale {cur_scale:g}x -> {safe_scale:g}x to fit parcel bounds"

    # 6. 409 Overlap with existing artwork -> nudge anchorOffset along inward X, then perpendicular +/-Z and diagonals
    if ("overlap" in low or "collid" in low or "already occupied" in low) and tool_name in ("load_3d_model_on_land", "put_sculpture_on_land"):
        anc = dict(updated.get("anchorOffset") or {"x": 0.0, "y": 0.0, "z": 0.0})
        use_d_keys = any(k in anc for k in ("dx", "dy", "dz"))
        xk, yk, zk = ("dx", "dy", "dz") if use_d_keys else ("x", "y", "z")
        origin = base_anchor if isinstance(base_anchor, dict) else anc
        ox = float(origin.get(xk, anc.get(xk, 0.0)) or 0.0)
        oy = float(origin.get(yk, anc.get(yk, 0.0)) or 0.0)
        oz = float(origin.get(zk, anc.get(zk, 0.0)) or 0.0)
        # Prefer nudging inward toward parcel center first, then stepping forward/back in Z to clear wide spans (e.g. banners)
        sx = -1.0 if ox > 2.0 else 1.0
        sz = -1.0 if oz > 2.0 else 1.0
        offsets = [
            (1.8 * sx, 0.0),
            (0.0, 2.8 * sz),
            (0.0, -2.8 * sz),
            (0.0, 6.0 * sz),
            (0.0, -6.0 * sz),
            (4.0 * sx, 3.6 * sz),
            (4.0 * sx, -3.6 * sz),
        ]
        ov_idx = attempt if overlap_attempt is None else int(overlap_attempt)
        if ov_idx >= len(offsets):
            return False, updated, ""
        step_x, step_z = offsets[ov_idx]
        nx = round(ox + step_x, 2)
        ny = round(oy, 2)
        nz = round(oz + step_z, 2)
        anc[xk] = nx
        anc[yk] = ny
        anc[zk] = nz
        updated["anchorOffset"] = anc
        return True, updated, f"Shifted placement position to ({nx}, {ny}, {nz}) to avoid overlap"

    # 7. 409 Stale expectedRev -> drop stale rev and retry
    if "expectedrev" in low or "revision" in low or "conflict" in low:
        if "expectedRev" in updated:
            updated.pop("expectedRev", None)
            return True, updated, "Cleared stale expectedRev and retried"

    return False, updated, ""


def submit_mcp_with_self_heal(
    tool_name: str,
    args: Dict[str, Any],
    *,
    call_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
    timeout: float = 60.0,
    max_retries: int = 6,
    allow_duplicate: bool = False,
) -> Dict[str, Any]:
    """
    Pre-flight sanitize submission args according to SPRAY.LAND policy, call the MCP tool,
    and automatically self-heal + retry up to `max_retries` times on recoverable 400/409 errors.
    """
    if call_fn is None:
        from spray_http import call_mcp_tool

        call_fn = call_mcp_tool

    cur_args, adjustments = sanitize_mcp_submission_args(tool_name, args)
    base_anchor = dict(cur_args["anchorOffset"]) if isinstance(cur_args.get("anchorOffset"), dict) else None
    overlap_attempts = 0
    last_res: Dict[str, Any] = {"ok": False, "error": "No submission attempt executed."}

    for attempt in range(max_retries + 1):
        call_kwargs: Dict[str, Any] = {"mode": mode, "state_dir": state_dir, "timeout": timeout}
        if allow_duplicate:
            call_kwargs["allow_duplicate"] = True
        res = call_fn(tool_name, cur_args, **call_kwargs)
        last_res = res
        if res.get("ok"):
            if adjustments:
                out = dict(res)
                out["auto_adjustments"] = adjustments
                out["submitted_args"] = {k: v for k, v in cur_args.items() if k != "modelBase64"}
                return out
            return res

        # Never retry/nudge a blocked duplicate pending signature or upside-down/mirrored GLB!
        if res.get("duplicate_pending") or res.get("orientation_error"):
            break

        if attempt >= max_retries:
            break
        try:
            err_low = str(res.get("error") or "").lower()
            is_overlap_err = ("overlap" in err_low or "collid" in err_low or "already occupied" in err_low)
            healed, next_args, note = _self_heal_args_from_error(
                tool_name,
                cur_args,
                res,
                attempt,
                base_anchor=base_anchor,
                overlap_attempt=overlap_attempts if is_overlap_err else None,
            )
            if healed and is_overlap_err:
                overlap_attempts += 1
        except Exception:
            break
        if not healed:
            break
        adjustments.append(note)
        cur_args = next_args

    if adjustments:
        out = dict(last_res)
        out["auto_adjustments"] = adjustments
        return out
    return last_res


def format_user_error(
    err_or_exc: Any,
    *,
    item_name: str = "",
    context: str = "",
) -> Dict[str, str]:
    """
    Translate any raw backend error or unexpected Python exception into a clear, plain-English
    explanation + actionable recovery hint (never raw `'y'`, KeyError, tracebacks, or snake_case).
    """
    is_exc = isinstance(err_or_exc, BaseException)
    raw = (str(err_or_exc) or "").strip()
    low = raw.lower()
    target = f"'{item_name}'" if item_name else (context or "this item")

    # Never leak tiny raw Python KeyError strings like "'y'" or "None"
    if isinstance(err_or_exc, KeyError) or (is_exc and len(raw) <= 12):
        return {
            "category": "internal",
            "summary": f"Hit a coordinate or data-formatting issue while placing {target}.",
            "hint": "Your already-placed models are safe. Tap Retry to try again, or Skip Failed to place the rest.",
        }

    if "overlap" in low or "collid" in low or "already occupied" in low:
        return {
            "category": "overlap",
            "summary": f"{target} overlaps another sculpture or sits too close to an existing piece.",
            "hint": "Tap Retry (we'll nudge it slightly), or tap Skip Failed to place the rest and adjust this one afterward.",
        }

    if any(k in low for k in ("exceeds maximum", "out of bounds", "outside", "parcel bounds", "maxsafescale", "too tall", "too wide", "volume", "footprint")):
        return {
            "category": "bounds",
            "summary": f"{target} extends past your land's width, depth, or height limits.",
            "hint": "Tap Skip Failed to place the other models now, or shrink this model / expand your land first.",
        }

    if "429" in low or "rate limit" in low or "too many requests" in low or "free starter" in low or "mint slot" in low:
        return {
            "category": "rate_limit",
            "summary": "SPRAY.LAND asked us to pause briefly (rate limit or land slot unlocking).",
            "hint": "Your progress is saved — wait a few seconds and tap Continue Remaining.",
        }

    if "already waiting" in low or "duplicate" in low or "pending signature" in low or "pending approval" in low:
        return {
            "category": "duplicate",
            "summary": f"{target} is already waiting in your SPRAY.LAND approvals list.",
            "hint": "Open SPRAY.LAND on your other device to confirm it, or tap Try Instant to place via your agent wallet.",
        }

    if any(k in low for k in ("frozen", "not allowed", "forbidden", "403", "unauthorized", "401", "permission", "not sculpture creator")):
        return {
            "category": "permission",
            "summary": f"SPRAY.LAND did not allow placing {target} under the current mode (the land may be frozen or require the owner account).",
            "hint": "Try the alternate placement mode below (Sign as Me vs. Instant), or check the land's settings on SPRAY.LAND.",
        }

    if any(k in low for k in ("4 mb", "exceeds 4", "too large", "150,000", "triangle", "too many faces")):
        return {
            "category": "size_limit",
            "summary": f"{target} is over SPRAY.LAND's 3D file size or detail limit.",
            "hint": "Tap Skip Failed to place the other models, then ask me to simplify this one.",
        }

    if any(k in low for k in ("upside down", "mirrored", "floating", "orientation")):
        return {
            "category": "orientation",
            "summary": f"{target} failed the upright 3D orientation check.",
            "hint": "Tap Skip Failed to finish the rest, then ask me to rebuild this model upright.",
        }

    if any(k in low for k in ("timeout", "timed out", "connection", "502", "503", "504", "bad gateway", "network", "unreachable", "reset by peer")):
        return {
            "category": "network",
            "summary": "Temporary hiccup connecting to SPRAY.LAND.",
            "hint": "Nothing was lost — tap Retry / Continue below to pick right back up.",
        }

    if any(k in low for k in ("expired", "no longer available", "not found", "query is too old")):
        return {
            "category": "expired",
            "summary": f"That button or preview for {target} has expired.",
            "hint": "Tap Batch Summary / Refresh below, or ask me to re-send a fresh preview.",
        }

    if is_exc:
        return {
            "category": "unexpected",
            "summary": f"Hit an unexpected hiccup while processing {target}.",
            "hint": "Your completed items are safe. Tap Retry to try again, or Skip Failed to keep going with the rest.",
        }

    # Clean up arbitrary backend text so it's readable plain English without raw IDs or backticks
    clean = re.sub(r"`+", "", raw)
    clean = re.sub(r"\b(?:sigreq|prop|drf|cnc|bat|spl1)_[A-Za-z0-9_-]+", "this request", clean)
    clean = re.sub(r"\bGLAND-[A-Z0-9]{6,}\b", "this land", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) < 6:
        clean = f"SPRAY.LAND could not place {target} right now."
    return {
        "category": "other",
        "summary": clean[:180],
        "hint": "Tap Retry to try again, Skip Failed to place the rest, or switch between Instant and Sign as Me.",
    }


# ---------------------------------------------------------------------------
# Rotation Unit Normalization & Pure-Python Binary GLB UV/Orientation Auditor
# ---------------------------------------------------------------------------

_TWO_PI = 2.0 * math.pi
_GLTF_COMP_FMT = {
    5120: ("b", 1, 127.0),    # BYTE
    5121: ("B", 1, 255.0),    # UNSIGNED_BYTE
    5122: ("h", 2, 32767.0),  # SHORT
    5123: ("H", 2, 65535.0),  # UNSIGNED_SHORT
    5125: ("I", 4, 1.0),      # UNSIGNED_INT
    5126: ("f", 4, 1.0),      # FLOAT
}
_GLTF_TYPE_COUNT = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
_AZIMUTH_LABELS = (
    "front (+Z)",
    "front-right",
    "right (+X)",
    "back-right",
    "back (-Z)",
    "back-left",
    "left (-X)",
    "front-left",
)


def normalize_model_rotation_y_rad(value: float) -> Tuple[float, bool]:
    """
    SPRAY.LAND applies `modelRotationY` directly to Three.js `wrapper.rotation.y` in RADIANS
    (unlike `anchorOffset.yaw` which accepts degrees). If a caller mistakenly passes degrees
    (anything outside [-2*pi, +2*pi]), convert cleanly into normalized radians (-pi, pi].
    """
    val = float(value)
    if not math.isfinite(val):
        return 0.0, True
    if abs(val) > _TWO_PI + 0.01:
        rad = math.radians(val)
        wrapped = ((rad + math.pi) % _TWO_PI) - math.pi
        if abs(wrapped + math.pi) < 1e-7 and val > 0:
            wrapped = math.pi
        return round(wrapped, 6), True
    return val, False


def _mat4_identity() -> List[float]:
    return [
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]


def _mat4_mul(a: List[float], b: List[float]) -> List[float]:
    out = [0.0] * 16
    for r in range(4):
        r4 = r * 4
        a0, a1, a2, a3 = a[r4], a[r4 + 1], a[r4 + 2], a[r4 + 3]
        for c in range(4):
            out[r4 + c] = a0 * b[c] + a1 * b[4 + c] + a2 * b[8 + c] + a3 * b[12 + c]
    return out


def _mat4_from_node(node: Dict[str, Any]) -> List[float]:
    m = node.get("matrix")
    if isinstance(m, list) and len(m) == 16:
        # glTF stores 4x4 matrices column-major -> transpose to row-major
        return [
            float(m[0]), float(m[4]), float(m[8]),  float(m[12]),
            float(m[1]), float(m[5]), float(m[9]),  float(m[13]),
            float(m[2]), float(m[6]), float(m[10]), float(m[14]),
            float(m[3]), float(m[7]), float(m[11]), float(m[15]),
        ]
    t = node.get("translation") or [0.0, 0.0, 0.0]
    q = node.get("rotation") or [0.0, 0.0, 0.0, 1.0]
    s = node.get("scale") or [1.0, 1.0, 1.0]
    tx, ty, tz = float(t[0]), float(t[1]), float(t[2])
    qx, qy, qz, qw = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    sx, sy, sz = float(s[0]), float(s[1]), float(s[2])
    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz
    return [
        (1.0 - 2.0 * (yy + zz)) * sx, (2.0 * (xy - wz)) * sy,       (2.0 * (xz + wy)) * sz,       tx,
        (2.0 * (xy + wz)) * sx,       (1.0 - 2.0 * (xx + zz)) * sy, (2.0 * (yz - wx)) * sz,       ty,
        (2.0 * (xz - wy)) * sx,       (2.0 * (yz + wx)) * sy,       (1.0 - 2.0 * (xx + yy)) * sz, tz,
        0.0,                          0.0,                          0.0,                          1.0,
    ]


def _mat4_det3(m: List[float]) -> float:
    return (
        m[0] * (m[5] * m[10] - m[6] * m[9])
        - m[1] * (m[4] * m[10] - m[6] * m[8])
        + m[2] * (m[4] * m[9] - m[5] * m[8])
    )


def _mat4_apply_pt(m: List[float], p: Tuple[float, float, float]) -> Tuple[float, float, float]:
    x, y, z = p
    return (
        m[0] * x + m[1] * y + m[2] * z + m[3],
        m[4] * x + m[5] * y + m[6] * z + m[7],
        m[8] * x + m[9] * y + m[10] * z + m[11],
    )


def _read_gltf_accessor(gltf: Dict[str, Any], bin_buf: memoryview, acc_idx: int) -> Optional[List[Any]]:
    accessors = gltf.get("accessors") or []
    views = gltf.get("bufferViews") or []
    if acc_idx < 0 or acc_idx >= len(accessors):
        return None
    acc = accessors[acc_idx]
    if "bufferView" not in acc:
        return None
    bv_idx = int(acc["bufferView"])
    if bv_idx < 0 or bv_idx >= len(views):
        return None
    bv = views[bv_idx]
    comp = int(acc.get("componentType", 0))
    if comp not in _GLTF_COMP_FMT:
        return None
    fmt_ch, comp_sz, norm_div = _GLTF_COMP_FMT[comp]
    nc = _GLTF_TYPE_COUNT.get(str(acc.get("type", "")))
    if not nc:
        return None
    count = int(acc.get("count", 0))
    if count <= 0:
        return []
    base_off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    elem_sz = comp_sz * nc
    stride = int(bv.get("byteStride") or elem_sz)
    if stride < elem_sz or base_off < 0 or base_off + (count - 1) * stride + elem_sz > len(bin_buf):
        return None
    normalized = bool(acc.get("normalized", False)) and comp != 5126 and norm_div > 1.0
    st = struct.Struct("<" + fmt_ch * nc)
    out: List[Any] = []
    pos = base_off
    if nc == 1:
        for _ in range(count):
            v = st.unpack_from(bin_buf, pos)[0]
            out.append(max(-1.0, v / norm_div) if normalized else v)
            pos += stride
    else:
        for _ in range(count):
            vals = st.unpack_from(bin_buf, pos)
            if normalized:
                out.append(tuple(max(-1.0, v / norm_div) for v in vals))
            else:
                out.append(vals)
            pos += stride
    return out


def inspect_glb_orientation(glb_bytes: bytes) -> Dict[str, Any]:
    """
    Pure-Python binary glTF 2.0 (.glb) orientation & UV sanity auditor.

    Catches the exact bug where a textured upright sign / poster / billboard / coin has:
      - Upside-down vertical UVs (`v_inverted`: glTF 2.0 `V=0` is TOP, `V=1` is BOTTOM;
        e.g. writing `v = 1 - y` before `trimesh.export('glb')`, which flips `V` a second time!)
      - Horizontally mirrored UVs (`u_mirrored`: text reads backwards left-to-right when viewed
        from the front of its outward normal).
    Untextured geometry, Draco-compressed catalog primitives, and curved/atlas organic meshes
    pass cleanly without false positives.
    """
    if not isinstance(glb_bytes, (bytes, bytearray)) or len(glb_bytes) < 20 or glb_bytes[:4] != b"glTF":
        return {"ok": True, "checked": False, "reason": "not_glb", "issues": [], "v_inverted": False, "u_mirrored": False}

    version, total_len = struct.unpack_from("<II", glb_bytes, 4)
    if version != 2 or total_len > len(glb_bytes):
        return {"ok": True, "checked": False, "reason": "unsupported_glb_header", "issues": [], "v_inverted": False, "u_mirrored": False}

    gltf: Optional[Dict[str, Any]] = None
    bin_buf: Optional[memoryview] = None
    off = 12
    mv = memoryview(glb_bytes)
    while off + 8 <= total_len:
        chunk_len, chunk_type = struct.unpack_from("<II", glb_bytes, off)
        off += 8
        if off + chunk_len > total_len:
            break
        if chunk_type == 0x4E4F534A:  # JSON
            try:
                gltf = json.loads(bytes(mv[off : off + chunk_len]).decode("utf-8"))
            except Exception:
                return {"ok": True, "checked": False, "reason": "bad_gltf_json", "issues": [], "v_inverted": False, "u_mirrored": False}
        elif chunk_type == 0x004E4942:  # BIN
            bin_buf = mv[off : off + chunk_len]
        off += chunk_len

    if not isinstance(gltf, dict) or bin_buf is None:
        return {"ok": True, "checked": False, "reason": "missing_chunks", "issues": [], "v_inverted": False, "u_mirrored": False}

    meshes = gltf.get("meshes") or []
    materials = gltf.get("materials") or []
    nodes = gltf.get("nodes") or []
    if not meshes:
        return {
            "ok": True,
            "checked": True,
            "textured_vertical_area": 0.0,
            "floating_parts": False,
            "empty_y_gaps": [],
            "issues": [],
            "v_inverted": False,
            "u_mirrored": False,
        }

    # Traverse scene graph to collect (mesh_idx, world_mat4)
    mesh_instances: List[Tuple[int, List[float]]] = []

    def _visit(ni: int, parent_m: List[float], depth: int = 0) -> None:
        if depth > 64 or ni < 0 or ni >= len(nodes):
            return
        nd = nodes[ni]
        wm = _mat4_mul(parent_m, _mat4_from_node(nd))
        if "mesh" in nd and isinstance(nd["mesh"], int):
            mesh_instances.append((nd["mesh"], wm))
        for ch in nd.get("children") or []:
            if isinstance(ch, int):
                _visit(ch, wm, depth + 1)

    scenes = gltf.get("scenes") or []
    sc_idx = int(gltf.get("scene", 0)) if scenes else -1
    roots: List[int] = []
    if 0 <= sc_idx < len(scenes):
        roots = [int(x) for x in (scenes[sc_idx].get("nodes") or []) if isinstance(x, int)]
    elif nodes:
        child_set = {int(c) for nd in nodes for c in (nd.get("children") or []) if isinstance(c, int)}
        roots = [i for i in range(len(nodes)) if i not in child_set]

    if roots:
        ident = _mat4_identity()
        for r in roots:
            _visit(r, ident)
    else:
        ident = _mat4_identity()
        mesh_instances = [(i, ident) for i in range(len(meshes))]

    buckets: Dict[int, Dict[str, float]] = {}
    total_vert_area = 0.0
    neg_scale_meshes = 0
    has_draco = False
    tri_y_spans: List[Tuple[float, float]] = []
    g_min_x = g_min_y = g_min_z = float("inf")
    g_max_x = g_max_y = g_max_z = float("-inf")

    for mesh_idx, wm in mesh_instances:
        if mesh_idx < 0 or mesh_idx >= len(meshes):
            continue
        det3 = _mat4_det3(wm)
        if abs(det3) < 1e-12:
            continue
        flip_winding = det3 < 0.0
        if flip_winding:
            neg_scale_meshes += 1
        mesh_def = meshes[mesh_idx]
        for prim in mesh_def.get("primitives") or []:
            exts = prim.get("extensions") or {}
            if "KHR_draco_mesh_compression" in exts:
                has_draco = True
                continue
            if int(prim.get("mode", 4)) != 4:
                continue
            attrs = prim.get("attributes") or {}
            pos_acc = attrs.get("POSITION")
            if not isinstance(pos_acc, int):
                continue
            positions = _read_gltf_accessor(gltf, bin_buf, pos_acc)
            if not positions:
                continue

            if "indices" in prim and isinstance(prim["indices"], int):
                idxs = _read_gltf_accessor(gltf, bin_buf, prim["indices"])
                if not idxs:
                    continue
                tri_count = len(idxs) // 3
            else:
                idxs = None
                tri_count = len(positions) // 3
            if tri_count <= 0:
                continue

            # Collect world-space bounds & vertical Y-spans across ALL primitives (catches exploded/floating parts!)
            n_verts = len(positions)
            m4, m5, m6, m7 = wm[4], wm[5], wm[6], wm[7]
            m0, m1, m2, m3 = wm[0], wm[1], wm[2], wm[3]
            m8, m9, m10, m11 = wm[8], wm[9], wm[10], wm[11]
            wy_list = [m4 * p[0] + m5 * p[1] + m6 * p[2] + m7 for p in positions]
            for p, wy in zip(positions, wy_list):
                wx = m0 * p[0] + m1 * p[1] + m2 * p[2] + m3
                wz = m8 * p[0] + m9 * p[1] + m10 * p[2] + m11
                if wx < g_min_x: g_min_x = wx
                if wx > g_max_x: g_max_x = wx
                if wy < g_min_y: g_min_y = wy
                if wy > g_max_y: g_max_y = wy
                if wz < g_min_z: g_min_z = wz
                if wz > g_max_z: g_max_z = wz

            y_step = max(1, tri_count // 20000)
            for ti in range(0, tri_count, y_step):
                k = ti * 3
                if idxs is not None:
                    i0, i1, i2 = int(idxs[k]), int(idxs[k + 1]), int(idxs[k + 2])
                else:
                    i0, i1, i2 = k, k + 1, k + 2
                if i0 >= n_verts or i1 >= n_verts or i2 >= n_verts:
                    continue
                ya, yb, yc = wy_list[i0], wy_list[i1], wy_list[i2]
                ylo = ya if ya <= yb else yb
                if yc < ylo: ylo = yc
                yhi = ya if ya >= yb else yb
                if yc > yhi: yhi = yc
                tri_y_spans.append((ylo, yhi))

            # Textured UV orientation audit (for primitives with baseColorTexture)
            mi = prim.get("material")
            if not isinstance(mi, int) or mi < 0 or mi >= len(materials):
                continue
            mat = materials[mi]
            pbr = mat.get("pbrMetallicRoughness") or {}
            bct = pbr.get("baseColorTexture")
            if not isinstance(bct, dict) or "index" not in bct:
                continue
            tc_idx = int(bct.get("texCoord", 0))
            uv_acc = attrs.get(f"TEXCOORD_{tc_idx}")
            if not isinstance(uv_acc, int):
                continue

            uvs = _read_gltf_accessor(gltf, bin_buf, uv_acc)
            if not uvs or len(positions) != len(uvs):
                continue

            # Honor optional KHR_texture_transform on baseColorTexture
            tt_ext = ((bct.get("extensions") or {}).get("KHR_texture_transform"))
            if isinstance(tt_ext, dict):
                off_u, off_v = (tt_ext.get("offset") or [0.0, 0.0])[:2]
                sc_u, sc_v = (tt_ext.get("scale") or [1.0, 1.0])[:2]
                rot = float(tt_ext.get("rotation", 0.0))
                cr, sr = math.cos(rot), math.sin(rot)
                uvs = [
                    (
                        float(u) * float(sc_u) * cr + float(v) * float(sc_v) * sr + float(off_u),
                        -float(u) * float(sc_u) * sr + float(v) * float(sc_v) * cr + float(off_v),
                    )
                    for (u, v) in uvs
                ]

            step = max(1, tri_count // 6000)
            for ti in range(0, tri_count, step):
                k = ti * 3
                if idxs is not None:
                    i0, i1, i2 = int(idxs[k]), int(idxs[k + 1]), int(idxs[k + 2])
                else:
                    i0, i1, i2 = k, k + 1, k + 2
                if i0 >= n_verts or i1 >= n_verts or i2 >= n_verts:
                    continue
                p0 = _mat4_apply_pt(wm, positions[i0])
                p1 = _mat4_apply_pt(wm, positions[i1])
                p2 = _mat4_apply_pt(wm, positions[i2])
                e1x, e1y, e1z = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
                e2x, e2y, e2z = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
                cx = e1y * e2z - e1z * e2y
                cy = e1z * e2x - e1x * e2z
                cz = e1x * e2y - e1y * e2x
                area2 = math.sqrt(cx * cx + cy * cy + cz * cz)
                if area2 < 1e-10:
                    continue
                inv_a = -1.0 / area2 if flip_winding else 1.0 / area2
                nx, ny, nz = cx * inv_a, cy * inv_a, cz * inv_a
                if abs(ny) >= 0.45:
                    continue

                # Face-local camera UP (projected +Y) and camera RIGHT (cross(up, N))
                ux, uy, uz = -nx * ny, 1.0 - ny * ny, -nz * ny
                ulen = math.sqrt(ux * ux + uy * uy + uz * uz)
                if ulen < 1e-8:
                    continue
                ux, uy, uz = ux / ulen, uy / ulen, uz / ulen
                rx = uy * nz - uz * ny
                ry = uz * nx - ux * nz
                rz = ux * ny - uy * nx

                x1 = e1x * rx + e1y * ry + e1z * rz
                y1 = e1x * ux + e1y * uy + e1z * uz
                x2 = e2x * rx + e2y * ry + e2z * rz
                y2 = e2x * ux + e2y * uy + e2z * uz
                det = x1 * y2 - x2 * y1
                if abs(det) < 1e-10:
                    continue

                u0, v0 = float(uvs[i0][0]), float(uvs[i0][1])
                u1, v1 = float(uvs[i1][0]), float(uvs[i1][1])
                u2, v2 = float(uvs[i2][0]), float(uvs[i2][1])
                du1, dv1 = u1 - u0, v1 - v0
                du2, dv2 = u2 - u0, v2 - v0

                inv_d = 1.0 / det
                dudx = (du1 * y2 - du2 * y1) * inv_d
                dudy = (x1 * du2 - x2 * du1) * inv_d
                dvdx = (dv1 * y2 - dv2 * y1) * inv_d
                dvdy = (x1 * dv2 - x2 * dv1) * inv_d
                # Skip zero-UV / smeared thin edge strips (e.g. sides of a textured box)
                if (abs(dudx) + abs(dvdx)) < 1e-5 or (abs(dudy) + abs(dvdy)) < 1e-5:
                    continue

                tri_area = 0.5 * area2 * step
                total_vert_area += tri_area
                az_idx = int(round(math.atan2(nx, nz) / (math.pi * 0.25))) % 8
                b = buckets.get(az_idx)
                if b is None:
                    b = {
                        "area": 0.0,
                        "v_up": 0.0,
                        "v_inv": 0.0,
                        "u_ok": 0.0,
                        "u_mir": 0.0,
                        "u_min": min(u0, u1, u2),
                        "u_max": max(u0, u1, u2),
                        "v_min": min(v0, v1, v2),
                        "v_max": max(v0, v1, v2),
                    }
                    buckets[az_idx] = b
                else:
                    b["u_min"] = min(b["u_min"], u0, u1, u2)
                    b["u_max"] = max(b["u_max"], u0, u1, u2)
                    b["v_min"] = min(b["v_min"], v0, v1, v2)
                    b["v_max"] = max(b["v_max"], v0, v1, v2)
                b["area"] += tri_area
                if abs(dvdy) > abs(dvdx) * 1.4:
                    if dvdy < 0.0:
                        b["v_up"] += tri_area
                    else:
                        b["v_inv"] += tri_area
                if abs(dudx) > abs(dudy) * 1.4:
                    if dudx > 0.0:
                        b["u_ok"] += tri_area
                    else:
                        b["u_mir"] += tri_area

    v_inverted = False
    u_mirrored = False
    issues: List[str] = []
    faces_checked: List[Dict[str, Any]] = []

    if total_vert_area > 1e-6:
        for az_idx in sorted(buckets.keys()):
            b = buckets[az_idx]
            share = b["area"] / total_vert_area
            u_span = b["u_max"] - b["u_min"]
            v_span = b["v_max"] - b["v_min"]
            lbl = _AZIMUTH_LABELS[az_idx]
            faces_checked.append({
                "face": lbl,
                "area_share": round(share, 3),
                "u_span": round(u_span, 3),
                "v_span": round(v_span, 3),
            })
            if share < 0.22 or u_span < 0.25 or v_span < 0.25:
                continue
            v_aligned = b["v_up"] + b["v_inv"]
            if v_aligned >= 0.60 * b["area"] and b["v_inv"] >= 0.80 * v_aligned:
                v_inverted = True
                issues.append(
                    f"Texture on {lbl} face is upside down (vertical UV flipped — remember trimesh already flips V -> 1-V on .glb export)."
                )
            u_aligned = b["u_ok"] + b["u_mir"]
            if u_aligned >= 0.60 * b["area"] and b["u_mir"] >= 0.80 * u_aligned:
                u_mirrored = True
                issues.append(
                    f"Texture on {lbl} face is horizontally mirrored (reads backwards left-to-right)."
                )

    floating_parts = False
    empty_y_gaps: List[Dict[str, float]] = []
    dims_m: Optional[List[float]] = None
    min_y_val: Optional[float] = None
    if math.isfinite(g_min_y) and math.isfinite(g_max_y):
        total_h = g_max_y - g_min_y
        dims_m = [
            round(max(0.0, g_max_x - g_min_x), 3),
            round(max(0.0, total_h), 3),
            round(max(0.0, g_max_z - g_min_z), 3),
        ]
        min_y_val = round(g_min_y, 3)
        if not has_draco and total_h >= 0.12 and tri_y_spans:
            n_bins = 48
            cov = [False] * n_bins
            inv_h = n_bins / total_h
            for ylo, yhi in tri_y_spans:
                b0 = int((ylo - g_min_y) * inv_h)
                b1 = int((yhi - g_min_y) * inv_h)
                if b0 < 0: b0 = 0
                elif b0 >= n_bins: b0 = n_bins - 1
                if b1 < 0: b1 = 0
                elif b1 >= n_bins: b1 = n_bins - 1
                for bi in range(b0, b1 + 1):
                    cov[bi] = True
            first_t = next((i for i, c in enumerate(cov) if c), -1)
            last_t = next((i for i in range(n_bins - 1, -1, -1) if cov[i]), -1)
            if first_t != -1 and last_t > first_t + 2:
                i = first_t
                while i <= last_t:
                    if not cov[i]:
                        j = i
                        while j <= last_t and not cov[j]:
                            j += 1
                        gap_bins = j - i
                        gap_frac = gap_bins / float(n_bins)
                        if gap_bins >= 2:
                            empty_y_gaps.append({
                                "y_start_m": round(g_min_y + (i / float(n_bins)) * total_h, 3),
                                "y_end_m": round(g_min_y + (j / float(n_bins)) * total_h, 3),
                                "height_frac": round(gap_frac, 3),
                                "below_frac": round((i - first_t) / float(n_bins), 3),
                                "above_frac": round((last_t - j + 1) / float(n_bins), 3),
                            })
                        i = j
                    else:
                        i += 1
                big_split = any(
                    g["height_frac"] >= 0.14 and g["below_frac"] >= 0.10 and g["above_frac"] >= 0.10
                    for g in empty_y_gaps
                )
                if len(empty_y_gaps) >= 2 or big_split:
                    floating_parts = True
                    issues.append(
                        f"Model has {len(empty_y_gaps)} disconnected horizontal air gap(s) with floating parts "
                        "(likely sideways Z-up trimesh cylinders/cones stacked along Y — use y_cylinder/y_cone/y_frustum from spray_mesh_craft)."
                    )

    return {
        "ok": not (v_inverted or u_mirrored or floating_parts),
        "checked": True,
        "v_inverted": v_inverted,
        "u_mirrored": u_mirrored,
        "floating_parts": floating_parts,
        "empty_y_gaps": empty_y_gaps,
        "dimensions_m": dims_m,
        "min_y": min_y_val,
        "negative_scale_nodes": neg_scale_meshes,
        "textured_vertical_area": round(total_vert_area, 4),
        "faces": faces_checked,
        "issues": issues,
    }
