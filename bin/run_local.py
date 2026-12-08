#!/usr/bin/env python3
"""
run_local.py — Cross-Platform Local Runner for SPRAY.LAND Agent (Windows / macOS / Linux).

Lets you run every @your_sprayland_bot workflow directly on your local machine using the exact
same code, wallet, skills, 3D preview generator, and Venice M-tier router as the Raspberry Pi.

Examples:
  python bin/run_local.py status
  python bin/run_local.py scout --place "San Francisco"
  python bin/run_local.py search-3d --query "cyber lantern"
  python bin/run_local.py generate-3d --prompt "neon torii portal gate" --parcel GLAND-DEMO --offline
  python bin/run_local.py sync-skills
  python bin/run_local.py refresh-models --dry-run
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent


def _run(script: str, args: list[str]) -> int:
    cmd = [sys.executable, str(BIN_DIR / script), *args]
    return subprocess.call(cmd)


def main() -> int:
    parser = argparse.ArgumentParser(description="Local Cross-Platform Runner for SPRAY.LAND Hermes Agent")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show local agent status card")
    p_sc = sub.add_parser("scout", help="Scout open & dormant lands with clickable links")
    p_sc.add_argument("--place", default=None)
    p_sc.add_argument("--lat", type=float, default=None)
    p_sc.add_argument("--lng", type=float, default=None)

    p_tg = sub.add_parser("target", help="Target a city or neighborhood to rank high-traffic open spots for max land")
    p_tg.add_argument("--area", required=True)
    p_tg.add_argument("--offline-ai", action="store_true")

    p_s3 = sub.add_parser("search-3d", help="Search all 6 connected 3D model repos")
    p_s3.add_argument("--query", required=True)
    p_s3.add_argument("--source", default="all")

    p_g3 = sub.add_parser("generate-3d", help="Generate custom specific 3D model & render preview PNG")
    p_g3.add_argument("--prompt", required=True)
    p_g3.add_argument("--parcel", default="GLAND-PREVIEW")
    p_g3.add_argument("--offline", action="store_true")

    sub.add_parser("sync-skills", help="Run daily upstream SPRAY.LAND skill & tooling sync")
    p_rm = sub.add_parser("refresh-models", help="Run weekly Venice live model router")
    p_rm.add_argument("--dry-run", action="store_true")

    sub.add_parser("my-lands", help="Show owned lands & clickable links")
    sub.add_parser("alerts", help="Check live SPRAY.LAND proposals, signatures & 72h timers")
    sub.add_parser("verify", help="Run full unit test suite & zero-leak secret scan")

    args = parser.parse_args()
    if args.cmd == "status":
        return _run("spray_cli.py", ["status", "--card"])
    if args.cmd == "scout":
        extra = ["scout", "--card"]
        if args.place:
            extra += ["--place", args.place]
        if args.lat is not None and args.lng is not None:
            extra += ["--lat", str(args.lat), "--lng", str(args.lng)]
        return _run("spray_scout.py", extra)
    if args.cmd == "target":
        extra = ["plan", "--area", args.area, "--card"]
        if args.offline_ai:
            extra.append("--offline-ai")
        return _run("spray_target.py", extra)
    if args.cmd == "search-3d":
        return _run("spray_models3d.py", ["search", "--query", args.query, "--source", args.source, "--card"])
    if args.cmd == "generate-3d":
        extra = ["generate-custom", "--prompt", args.prompt, "--parcel", args.parcel, "--no-tg"]
        if args.offline:
            extra.append("--offline")
        return _run("spray_models3d.py", extra)
    if args.cmd == "sync-skills":
        return _run("spray_sync.py", ["sync", "--card"])
    if args.cmd == "refresh-models":
        extra = ["refresh"]
        if args.dry_run:
            extra.append("--dry-run")
        return _run("spray_venice.py", extra)
    if args.cmd == "my-lands":
        return _run("spray_cli.py", ["my-lands", "--card"])
    if args.cmd == "alerts":
        return _run("spray_alerts.py", ["check", "--card"])
    if args.cmd == "verify":
        repo = BIN_DIR.parent
        rc1 = subprocess.call([sys.executable, "-m", "unittest", "discover", "-s", str(repo / "tests"), "-v"])
        rc2 = subprocess.call([sys.executable, str(repo / "tests" / "secret_scan.py"), str(repo)])
        return 0 if (rc1 == 0 and rc2 == 0) else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
