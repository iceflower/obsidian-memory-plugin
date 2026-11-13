#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "vault_lock.py"


def load_module():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("vault_lock", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


T0 = dt.datetime(2026, 11, 13, 1, 0, tzinfo=dt.timezone.utc)


def test_each_owner_writes_only_its_own_file_and_earliest_wins() -> None:
    lock = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # simulate two devices that acquired before syncing: write B first, then A with an earlier time
        lock.acquire(root, "task:x", agent_id="claude-b", device_id="laptop", apply=True, now=T0 + dt.timedelta(seconds=5))
        lock_dir = root / "12-shared/locks" / lock.lock_slug("task:x")
        lock._write_record(root, "task:x", {
            "schema_version": 1, "lock": "task:x", "owner": "claude-a@macbook", "agent_id": "claude-a",
            "device_id": "macbook", "nonce": "n", "acquired_at": lock._iso(T0), "renewed_at": lock._iso(T0),
            "lease_expires_at": lock._iso(T0 + dt.timedelta(hours=1)), "status": "held", "note": "", "mode": "sync-file",
        })
        assert sorted(p.name for p in lock_dir.glob("*.json")) == ["claude-a@macbook.json", "claude-b@laptop.json"]
        state = lock.lock_state(root, "task:x", now=T0 + dt.timedelta(minutes=1))
        assert state["holder"] == "claude-a@macbook"
        assert state["contenders"] == ["claude-b@laptop"]
        later = T0 + dt.timedelta(minutes=10)
        assert lock.verify(root, "task:x", agent_id="claude-b", device_id="laptop", now=later)["verdict"] == "lost"
        assert lock.verify(root, "task:x", agent_id="claude-a", device_id="macbook", now=later)["verdict"] == "confirmed"
        assert lock.verify(root, "task:x", agent_id="claude-a", device_id="macbook", settle=3600, now=later)["verdict"] == "winning_unsettled"


def test_held_lock_blocks_others_until_lease_expires_or_release() -> None:
    lock = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lock.acquire(root, "n", agent_id="a", device_id="d1", ttl=60, apply=True, now=T0)
        try:
            lock.acquire(root, "n", agent_id="b", device_id="d2", apply=True, now=T0 + dt.timedelta(seconds=30))
        except lock.LockHeld:
            pass
        else:
            raise AssertionError("live lease must block another owner")
        renewed = lock.acquire(root, "n", agent_id="a", device_id="d1", ttl=60, apply=True, now=T0 + dt.timedelta(seconds=40))
        assert renewed["status"] == "renewed" and renewed["record"]["acquired_at"] == lock._iso(T0)
        taken = lock.acquire(root, "n", agent_id="b", device_id="d2", apply=True, now=T0 + dt.timedelta(seconds=200))
        assert taken["status"] == "acquired"
        lock.release(root, "n", agent_id="b", device_id="d2", apply=True, now=T0 + dt.timedelta(seconds=210))
        assert lock.lock_state(root, "n", now=T0 + dt.timedelta(seconds=220))["state"] == "free"


def test_completed_lock_never_expires_and_dry_run_writes_nothing() -> None:
    lock = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        preview = lock.acquire(root, "h", agent_id="a", device_id="d1", now=T0)
        assert preview["status"] == "dry-run" and not (root / "12-shared/locks").exists()
        lock.acquire(root, "h", agent_id="a", device_id="d1", ttl=10, apply=True, now=T0)
        lock.complete(root, "h", agent_id="a", device_id="d1", apply=True, now=T0)
        far = T0 + dt.timedelta(days=365)
        assert lock.lock_state(root, "h", now=far)["state"] == "completed"
        try:
            lock.acquire(root, "h", agent_id="b", device_id="d2", apply=True, now=far)
        except lock.LockHeld:
            pass
        else:
            raise AssertionError("completed lock is claim-once")


def test_invalid_owner_parts_and_cli_approval_gate() -> None:
    lock = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        try:
            lock.acquire(root, "n", agent_id="../x", device_id="d", apply=True)
        except lock.LockError:
            pass
        else:
            raise AssertionError("path-like agent ids must be rejected")
        env = {k: v for k, v in os.environ.items() if k != "MEMORY_OPERATOR_APPROVED"}
        base = [sys.executable, str(SCRIPT), "--vault", str(root)]
        args = ["acquire", "--name", "n", "--agent-id", "a", "--device-id", "d", "--apply"]
        assert subprocess.run(base + args, env=env, capture_output=True, text=True).returncode == 1
        ok = subprocess.run(base + args, env={**env, "MEMORY_OPERATOR_APPROVED": "1"}, capture_output=True, text=True)
        assert ok.returncode == 0, ok.stderr
        held = subprocess.run(base + ["acquire", "--name", "n", "--agent-id", "b", "--device-id", "d", "--apply"], env={**env, "MEMORY_OPERATOR_APPROVED": "1"}, capture_output=True, text=True)
        assert held.returncode == 3
        listed = subprocess.run(base + ["list", "--json"], env=env, capture_output=True, text=True)
        assert json.loads(listed.stdout)[0]["holder"] == "a@d"


if __name__ == "__main__":
    test_each_owner_writes_only_its_own_file_and_earliest_wins()
    test_held_lock_blocks_others_until_lease_expires_or_release()
    test_completed_lock_never_expires_and_dry_run_writes_nothing()
    test_invalid_owner_parts_and_cli_approval_gate()
    print("vault_lock tests passed")
