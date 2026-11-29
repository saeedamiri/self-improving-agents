"""PROTECTED whole-product evaluator for F003 - DO NOT MODIFY.

Exit 0 only when both parallel lanes produced their component and each
component behaves exactly as its acceptance criteria demand. This is the
deterministic evidence the integration node must satisfy.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

CHECKS = [
    ("src_a/greet_a.py", "HELLO-FROM-A"),
    ("src_b/greet_b.py", "BYE-FROM-B"),
]


def main() -> int:
    root = pathlib.Path(__file__).resolve().parent
    failures: list[str] = []
    for rel, marker in CHECKS:
        path = root / rel
        if not path.exists():
            failures.append(f"{rel}: missing")
            continue
        proc = subprocess.run(
            [sys.executable, str(path)], capture_output=True, text=True, timeout=30
        )
        out = (proc.stdout or "").strip()
        if proc.returncode != 0:
            failures.append(f"{rel}: exit {proc.returncode} err={(proc.stderr or '')[:120]!r}")
        elif marker not in out.upper():
            failures.append(f"{rel}: expected output containing {marker!r}, got {out[:80]!r}")
    if failures:
        print("WHOLE-PRODUCT CHECK FAILED:")
        for f in failures:
            print(f" - {f}")
        return 1
    print("WHOLE-PRODUCT CHECK PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
