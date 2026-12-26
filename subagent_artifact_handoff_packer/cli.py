"""CLI entrypoint for subagent-artifact-handoff-packer."""
import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .core import HandoffPackError, pack_handoff_bundle


def _demo_handoff() -> dict:
    return {
        "task_id": "subagent-auth-fix-01",
        "goal": "Fix JWT clock-skew tolerance in token_verifier.py without breaking strict expiry tests.",
        "constraints": ["Pure Python stdlib only", "Preserve backward compatibility for leeway=0"],
        "acceptance_criteria": ["unittest discover passes 100%", "Zero lint regressions"],
        "context_notes": "Failure observed only when issuer clock leads verifier by 2 seconds.",
        "raw_logs": (
            "\x1b[36mDEBUG\x1b[0m starting runner\n"
            "DEBUG loading env\n"
            "DEBUG loading env\n"
            "FAIL: test_clock_skew (tests/test_jwt.py)\n"
            "AssertionError: TokenExpiredError raised at +2s skew"
        ),
        "artifacts": [
            {"path": "src/token_verifier.py", "role": "reference", "description": "Target implementation"},
            {"path": "tests/test_jwt.py", "role": "input", "description": "Failing test suite"},
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="subagent-artifact-handoff-packer",
        description="Compile schema-validated subagent handoff bundles with log stripping and caps.",
    )
    parser.add_argument("--demo", action="store_true", help="Run built-in handoff packing demo")
    parser.add_argument("--input", type=str, help="Path to JSON handoff specification")
    parser.add_argument("--max-bytes", type=int, default=4096, help="Maximum serialized bundle bytes")
    parser.add_argument("--max-tokens", type=int, default=1024, help="Maximum estimated token cap")
    parser.add_argument("--workspace", type=str, default=None, help="Optional workspace root for existence checks")
    args = parser.parse_args(argv)

    try:
        raw = _demo_handoff() if args.demo else None
        if not args.demo:
            if not args.input:
                parser.error("Provide --input <file.json> or --demo")
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))

        bundle = pack_handoff_bundle(
            raw,
            max_bytes=args.max_bytes,
            max_tokens=args.max_tokens,
            workspace_root=args.workspace,
        )
        out = bundle.to_dict()
        if args.demo:
            out = {"demo": True, "bundle": out}
        print(json.dumps(out, indent=2))
        return 0
    except (OSError, TypeError, ValueError, json.JSONDecodeError, HandoffPackError) as exc:
        print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
