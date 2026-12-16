#!/usr/bin/env python3
"""
spray_resume.py — Durable HMAC-Authenticated Resume Queue & Offline Catch-Up Engine.

Guarantees @your_sprayland_bot restarts cleanly after gateway restarts, updates, or Raspberry Pi
power outages and picks up right where it went offline:
1. Records live heartbeat + active task context in `~/.sprayland/offline_cursor.json`.
2. Stores multi-step tasks (solidification runs, batch scouts, activity publishes) as
   HMAC-signed records in `~/.sprayland/resume_queue/<job_id>.json` (fail-closed).
3. On startup / recovery (`spray_resume.py resume --notify`):
   - Measures offline duration since `last_seen_at`
   - Resumes interrupted HMAC-verified jobs idempotently
   - Surfaces any pending 3D model preview approvals, expiring dormant lands (<18h),
     and pending signatures/proposals discovered while offline
   - Re-pins the Kitchen Sink keyboard and runs a quick ready-to-find-land scout on boot!
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from spray_confirm import get_state_dir, sign_resume_record, verify_resume_record
from spray_http import get_owner_pairing
from spray_models3d import list_pending_drafts
from spray_notify import pairing_instructions_text, send_telegram
from spray_scout import (
    build_scout_inline_rows,
    format_scout_card,
    hours_until_iso,
    load_watched_lands,
    scout_area,
    suggest_next_open_plaza,
)


def _resume_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "resume_queue"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _cursor_path(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "offline_cursor.json"


def _atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".res_tmp_{os.getpid()}_{secrets.token_hex(4)}.json"
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def record_heartbeat(
    *,
    active_parcel: Optional[str] = None,
    active_task: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    cp = _cursor_path(state_dir)
    prev: Dict[str, Any] = {}
    if cp.exists():
        try:
            prev = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
    now = int(time.time())
    cur = {
        "last_seen_at": now,
        "active_parcel": active_parcel if active_parcel is not None else prev.get("active_parcel", ""),
        "active_task": active_task if active_task is not None else prev.get("active_task", ""),
        "boot_count": int(prev.get("boot_count", 0)),
    }
    _atomic_write(cp, cur)
    return cur


def enqueue_job(
    kind: str,
    payload: Dict[str, Any],
    *,
    job_id: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    jid = job_id or f"job_{secrets.token_hex(5)}"
    now = int(time.time())
    rec: Dict[str, Any] = {
        "job_id": jid,
        "kind": kind,
        "status": "pending",
        "payload": payload,
        "created_at": now,
        "updated_at": now,
        "attempts": 0,
    }
    rec["hmac_sig"] = sign_resume_record(rec, state_dir)
    _atomic_write(_resume_dir(state_dir) / f"{jid}.json", rec)
    return rec


def complete_job(job_id: str, result: Optional[Dict[str, Any]] = None, state_dir: Optional[Path] = None) -> bool:
    p = _resume_dir(state_dir) / f"{job_id}.json"
    if not p.exists():
        return False
    rec = json.loads(p.read_text(encoding="utf-8"))
    rec["status"] = "completed"
    rec["updated_at"] = int(time.time())
    if result is not None:
        rec["result"] = result
    rec["hmac_sig"] = sign_resume_record(rec, state_dir)
    _atomic_write(p, rec)
    return True


def list_jobs(state_dir: Optional[Path] = None) -> Dict[str, Any]:
    jobs: List[Dict[str, Any]] = []
    active = 0
    for p in sorted(_resume_dir(state_dir).glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
            valid = verify_resume_record(rec, state_dir)
            rec["hmac_valid"] = valid
            if rec.get("status") in ("pending", "running") and valid:
                active += 1
            jobs.append(rec)
        except Exception:
            continue
    return {"ok": True, "active_count": active, "jobs": jobs}


def resume_from_offline(
    *,
    boot: bool = False,
    notify: bool = False,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Detect downtime, resume HMAC-verified interrupted jobs, catch up alerts & ready-to-scout state."""
    cp = _cursor_path(state_dir)
    now = int(time.time())
    prev_cursor: Dict[str, Any] = {}
    if cp.exists():
        try:
            prev_cursor = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            prev_cursor = {}

    last_seen = int(prev_cursor.get("last_seen_at") or 0)
    offline_s = max(0, now - last_seen) if last_seen > 0 else 0

    # Resume any valid pending/running jobs
    resumed: List[Dict[str, Any]] = []
    rejected_tampered: List[str] = []
    for p in sorted(_resume_dir(state_dir).glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if rec.get("status") not in ("pending", "running"):
            continue
        if not verify_resume_record(rec, state_dir):
            rejected_tampered.append(p.name)
            continue
        if int(rec.get("attempts", 0)) >= 5:
            rec["status"] = "failed_max_attempts"
            rec["hmac_sig"] = sign_resume_record(rec, state_dir)
            _atomic_write(p, rec)
            continue

        rec["attempts"] = int(rec.get("attempts", 0)) + 1
        rec["updated_at"] = now
        kind = rec.get("kind")
        payload = rec.get("payload") or {}

        if kind == "scout_zone":
            sres = scout_area(
                lat=payload.get("lat"),
                lng=payload.get("lng"),
                place=payload.get("place"),
                radius_m=int(payload.get("radius", 3500)),
                state_dir=state_dir,
            )
            rec["status"] = "completed" if sres.get("ok") else "pending"
            rec["result"] = {"ok": sres.get("ok"), "zone": sres.get("zone"), "totalFound": sres.get("totalFound")}
        else:
            # Mark generic jobs ready for operator continuation
            rec["status"] = "resumed_ready"

        rec["hmac_sig"] = sign_resume_record(rec, state_dir)
        _atomic_write(p, rec)
        resumed.append({"job_id": rec["job_id"], "kind": kind, "status": rec["status"]})

    # Inspect pending previews & urgent watched dormant lands
    pending_previews = list_pending_drafts(state_dir)
    watched = load_watched_lands(state_dir)
    urgent_lands: List[Dict[str, Any]] = []
    for pid, info in watched.items():
        if str(info.get("status", "")).lower() != "dormant":
            continue
        hrs = hours_until_iso(str(info.get("leaseExpiresAt") or ""))
        if hrs is not None and hrs <= 18.0:
            urgent_lands.append({"parcelId": pid, "name": info.get("name", pid), "hoursRemaining": hrs, "url": info.get("url")})

    # Update heartbeat cursor
    cur = {
        "last_seen_at": now,
        "last_resume_at": now,
        "last_offline_seconds": offline_s,
        "active_parcel": prev_cursor.get("active_parcel", ""),
        "active_task": prev_cursor.get("active_task", ""),
        "boot_count": int(prev_cursor.get("boot_count", 0)) + (1 if boot else 0),
    }
    _atomic_write(cp, cur)

    resumable_batches: List[Dict[str, Any]] = []
    try:
        from spray_batch import format_batch_resume_card, list_resumable_batches

        resumable_batches = list_resumable_batches(state_dir=state_dir)
    except Exception:
        resumable_batches = []

    if notify:
        should_ping = boot or bool(resumed) or bool(urgent_lands) or bool(resumable_batches) or (offline_s >= 300)
        if should_ping:
            lines = ["🟢 SPRAY.LAND Agent Online & Ready to Find Land"]
            if offline_s >= 60:
                mins = offline_s // 60
                lines.append(f"• Resumed after ~{mins}m offline — state & cursor intact.")
            if resumed:
                lines.append(f"• Resumed {len(resumed)} interrupted job(s).")
            if resumable_batches:
                lines.append(f"• {len(resumable_batches)} approved 3D batch(es) ready to resume where left off.")
            if pending_previews:
                lines.append(f"• {len(pending_previews)} 3D model preview(s) awaiting your approval.")
            if urgent_lands:
                for u in urgent_lands[:3]:
                    lines.append(f"• ⏳ Urgent ({u['hoursRemaining']:.1f}h left): {u['name']} — {u['url']}")
            if not get_owner_pairing(state_dir):
                lines.append("")
                lines.append(pairing_instructions_text())
            send_telegram("\n".join(lines), preset="kitchen-sink")

            for rb in resumable_batches[:2]:
                rcard, rrows = format_batch_resume_card(rb["batch"])
                send_telegram(rcard, inline_rows=rrows, disable_preview=True)

            if boot:
                sres = suggest_next_open_plaza(state_dir=state_dir)
                if sres.get("ok"):
                    send_telegram(
                        format_scout_card(sres, state_dir=state_dir),
                        inline_rows=build_scout_inline_rows(sres, state_dir=state_dir),
                    )

    return {
        "ok": True,
        "offline_seconds": offline_s,
        "resumed_count": len(resumed),
        "resumed": resumed,
        "rejected_tampered": rejected_tampered,
        "resumable_batches_count": len(resumable_batches),
        "resumable_batches": [{k: v for k, v in rb.items() if k != "batch"} for rb in resumable_batches],
        "pending_previews_count": len(pending_previews),
        "urgent_lands": urgent_lands,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Durable Resume Queue & Offline Catch-Up")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List durable resume queue records")
    p_hb = sub.add_parser("heartbeat", help="Update online cursor heartbeat")
    p_hb.add_argument("--parcel", default=None)
    p_hb.add_argument("--task", default=None)

    p_rs = sub.add_parser("resume", help="Resume interrupted jobs & catch up offline state")
    p_rs.add_argument("--boot", action="store_true")
    p_rs.add_argument("--notify", action="store_true")

    args = parser.parse_args()
    if args.cmd == "list":
        print(json.dumps(list_jobs(), indent=2))
        return 0
    if args.cmd == "heartbeat":
        print(json.dumps({"ok": True, "cursor": record_heartbeat(active_parcel=args.parcel, active_task=args.task)}, indent=2))
        return 0
    if args.cmd == "resume":
        print(json.dumps(resume_from_offline(boot=args.boot, notify=args.notify), indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
