#!/usr/bin/env python3
r"""scripts/dry_recon.py — U2 Zero-API Local Dry-Recon CLI (outside harness/).

Runs the exact Turn-0 pre-flight probe (`harness.recon.run_local_dry_recon`) against
any local PLE task directory with ZERO LLM calls ($0 API cost) to verify file parsing,
hidden Excel tab discovery, PDF TOC extraction, deliverable contracts, and archetype routing.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.recon import run_local_dry_recon


def main() -> int:
    parser = argparse.ArgumentParser(description="Run zero-API Turn-0 dry-recon on a task directory.")
    parser.add_argument("task_dir", help="Path to local task workspace directory")
    parser.add_argument("--instruction", default="", help="Optional task instruction override")
    parser.add_argument("--has-mcp", action="store_true", help="Simulate active MCP server endpoints")
    parser.add_argument("--out", default="", help="Optional JSON output file path")
    args = parser.parse_args()

    result = run_local_dry_recon(args.task_dir, instruction=args.instruction, has_mcp=args.has_mcp)
    text = json.dumps(result, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Wrote dry-recon report to {args.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())