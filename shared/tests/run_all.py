#!/usr/bin/env python3
"""Run all operator and graph tests in shared/tests/ with a clean environment."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path


def clean_env() -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("OBSIDIAN_") and k != "MEMORY_OPERATOR_APPROVED"
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def discover_tests(tests_root: Path) -> list[Path]:
    found: list[Path] = []
    for sub in ("operator", "graph"):
        target = tests_root / sub
        if target.is_dir():
            found.extend(sorted(target.glob("test_*.py")))
    return found


def main() -> int:
    tests_root = Path(__file__).resolve().parent
    tests = discover_tests(tests_root)
    if not tests:
        print("No tests found under", tests_root, file=sys.stderr)
        return 2
    env = clean_env()
    failed: list[tuple[Path, int, str]] = []
    started = time.monotonic()
    for test_path in tests:
        t0 = time.monotonic()
        res = subprocess.run(
            [sys.executable, "-B", str(test_path)],
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        elapsed = time.monotonic() - t0
        rel_name = test_path.relative_to(tests_root).as_posix()
        if res.returncode == 0:
            print(f"[PASS] {rel_name} ({elapsed:.2f}s)")
        else:
            print(f"[FAIL] {rel_name} (exit {res.returncode}, {elapsed:.2f}s)")
            failed.append((test_path, res.returncode, res.stdout))
    total_elapsed = time.monotonic() - started
    passed = len(tests) - len(failed)
    print(f"\nSummary: {passed}/{len(tests)} test files passed in {total_elapsed:.2f}s")
    if failed:
        for test_path, code, output in failed:
            print(f"\n--- FAILED: {test_path} (exit {code}) ---\n{output}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
