#!/usr/bin/env python3
"""Cross-device lease locks carried by the synced vault (sync-file based).

Each owner (agent@device) writes ONLY its own record file, so file sync (Obsidian Git,
Syncthing, iCloud ...) never has to merge two writers of the same file:

    12-shared/locks/<lock-slug>/<agent_id>@<device_id>.json

Resolution is deterministic on every device once the files have synced: among live
records (status held/completed, lease not expired; completed never expires) the winner is
the earliest `acquired_at`, ties broken by owner key. A claimant that is not the winner
after sync has lost and must yield.

Guarantee level (weak, by design of this mode): two devices that acquire before either
has synced will both see "acquired" locally. Once synced, exactly one of them wins
`verify`. A record is `confirmed` when it is the winner AND older than the settle window
(default 300 s, set it to the sync interval). Act on a lock only after `verify` says
confirmed, or accept the race.

TODO(git-lease): replace/augment with a Git push lease (commit the record, a rejected
push = someone else won) once the dedicated agent-memory Git remote exists. The record
format already carries everything the Git mode needs (owner, nonce, acquired_at, lease).

Public functions (importable): acquire, release, complete, verify, lock_state, list_locks.

Usage:
  python3 12-shared/scripts/vault_lock.py status --name NAME [--json]
  python3 12-shared/scripts/vault_lock.py list [--json]
  MEMORY_OPERATOR_APPROVED=1 python3 12-shared/scripts/vault_lock.py acquire --name NAME [--ttl SEC] --apply
  python3 12-shared/scripts/vault_lock.py verify --name NAME [--settle SEC]
  MEMORY_OPERATOR_APPROVED=1 python3 12-shared/scripts/vault_lock.py release|complete --name NAME --apply
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path

from _operator_utils import markdown_table, vault_root

SCHEMA_VERSION = 1
LOCKS_DIR = Path("12-shared/locks")
DEFAULT_TTL = 3600
DEFAULT_SETTLE = 300
LIVE = {"held", "completed"}


class LockError(RuntimeError):
    """A lock operation cannot proceed safely."""


class LockHeld(LockError):
    """Someone else holds the lock."""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(value: dt.datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _parse(value: str) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _safe_part(value: str, label: str) -> str:
    value = str(value or "").strip()
    if not value or not re.fullmatch(r"[A-Za-z0-9._-]+", value) or value in {".", ".."}:
        raise LockError(f"invalid {label}: {value!r}")
    return value


def lock_slug(name: str) -> str:
    name = str(name or "").strip()
    if not name:
        raise LockError("lock name is required")
    readable = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:60] or "lock"
    return f"{readable}-{hashlib.sha256(name.encode('utf-8')).hexdigest()[:10]}"


def owner_key(agent_id: str, device_id: str) -> str:
    return f"{_safe_part(agent_id, 'agent_id')}@{_safe_part(device_id, 'device_id')}"


def _lock_dir(root: Path, name: str) -> Path:
    cursor = root
    for part in (*LOCKS_DIR.parts, lock_slug(name)):
        cursor = cursor / part
        if cursor.is_symlink():
            raise LockError("lock directory path contains a symlink")
    return cursor


def _read_records(directory: Path) -> list[dict]:
    records = []
    if directory.is_symlink() or not directory.is_dir():
        return records
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink():
            continue
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(item, dict) and item.get("owner"):
            item["_file"] = path.name
            records.append(item)
    return records


def _is_live(record: dict, now: dt.datetime) -> bool:
    status = record.get("status")
    if status == "completed":
        return True
    if status != "held":
        return False
    expires = _parse(record.get("lease_expires_at", ""))
    return bool(expires and expires > now)


def _sort_key(record: dict) -> tuple:
    acquired = _parse(record.get("acquired_at", "")) or dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    return (acquired, record.get("owner", ""))


def _evaluate_records(name: str, slug: str, records: list[dict], now: dt.datetime) -> dict:
    live = sorted((r for r in records if _is_live(r, now)), key=_sort_key)
    winner = live[0] if live else None
    return {
        "name": name,
        "slug": slug,
        "holder": winner.get("owner") if winner else None,
        "winner": {k: v for k, v in winner.items() if not k.startswith("_")} if winner else None,
        "contenders": [r.get("owner") for r in live[1:]],
        "records": [{k: v for k, v in r.items() if not k.startswith("_")} for r in records],
        "state": "free" if not winner else winner.get("status"),
    }


def lock_state(root: Path, name: str, now: dt.datetime | None = None) -> dict:
    now = now or _now()
    records = _read_records(_lock_dir(root, name))
    return _evaluate_records(name, lock_slug(name), records, now)


def _write_record(root: Path, name: str, record: dict) -> Path:
    directory = _lock_dir(root, name)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{record['owner']}.json"
    if target.is_symlink():
        raise LockError("lock record is a symlink")
    payload = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise
    return target


def _own_record(root: Path, name: str, owner: str) -> dict | None:
    path = _lock_dir(root, name) / f"{owner}.json"
    if path.is_symlink():
        raise LockError("lock record is a symlink")
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def acquire(
    root: Path, name: str, *, agent_id: str, device_id: str, ttl: int = DEFAULT_TTL,
    note: str = "", apply: bool = False, now: dt.datetime | None = None,
) -> dict:
    """Take or renew the lease. Raises LockHeld when another live owner is ahead of us."""
    now = now or _now()
    if ttl <= 0:
        raise LockError("ttl must be positive")
    owner = owner_key(agent_id, device_id)
    state = lock_state(root, name, now)
    winner = state["winner"]
    if winner and winner.get("owner") != owner:
        raise LockHeld(f"lock {name!r} is held by {winner.get('owner')} ({winner.get('status')}) until {winner.get('lease_expires_at') or 'completion'}")
    mine = _own_record(root, name, owner)
    renew = bool(mine and _is_live(mine, now) and mine.get("status") == "held")
    if mine and mine.get("status") == "completed":
        raise LockError(f"lock {name!r} is already completed by this owner")
    record = {
        "schema_version": SCHEMA_VERSION,
        "lock": name,
        "owner": owner,
        "agent_id": agent_id,
        "device_id": device_id,
        "nonce": mine.get("nonce") if renew else uuid.uuid4().hex,
        "acquired_at": mine.get("acquired_at") if renew else _iso(now),
        "renewed_at": _iso(now),
        "lease_expires_at": _iso(now + dt.timedelta(seconds=ttl)),
        "status": "held",
        "note": note,
        "mode": "sync-file",
    }
    if not apply:
        return {"status": "dry-run", "action": "renew" if renew else "acquire", "record": record, "state": state["state"]}
    _write_record(root, name, record)
    return {
        "status": "renewed" if renew else "acquired",
        "record": record,
        "confirmed": False,
        "next": "run `vault_lock.py verify` after the vault has synced (settle window) before acting",
    }


def _finish(root: Path, name: str, *, agent_id: str, device_id: str, status: str, apply: bool, now: dt.datetime | None = None) -> dict:
    now = now or _now()
    owner = owner_key(agent_id, device_id)
    mine = _own_record(root, name, owner)
    if not mine or mine.get("status") not in LIVE:
        raise LockError(f"no live record of {owner} for lock {name!r}")
    if status == "released" and mine.get("status") == "completed":
        raise LockError(f"lock {name!r} is completed and cannot be released")
    if status == "completed":
        state = lock_state(root, name, now)
        if state["holder"] != owner:
            raise LockError(f"cannot complete: {state['holder']} is the winner of {name!r}")
    record = dict(mine)
    record.update({"status": status, f"{status}_at": _iso(now)})
    if not apply:
        return {"status": "dry-run", "record": record}
    _write_record(root, name, record)
    return {"status": status, "record": record}


def release(root: Path, name: str, *, agent_id: str, device_id: str, apply: bool = False, now: dt.datetime | None = None) -> dict:
    return _finish(root, name, agent_id=agent_id, device_id=device_id, status="released", apply=apply, now=now)


def complete(root: Path, name: str, *, agent_id: str, device_id: str, apply: bool = False, now: dt.datetime | None = None) -> dict:
    """Mark the work behind the lock done; a completed record never expires (claim-once)."""
    return _finish(root, name, agent_id=agent_id, device_id=device_id, status="completed", apply=apply, now=now)


def verify(root: Path, name: str, *, agent_id: str, device_id: str, settle: int = DEFAULT_SETTLE, now: dt.datetime | None = None) -> dict:
    now = now or _now()
    owner = owner_key(agent_id, device_id)
    state = lock_state(root, name, now)
    mine = _own_record(root, name, owner)
    if not mine or not _is_live(mine, now):
        verdict = "not_held"
    elif state["holder"] != owner:
        verdict = "lost"
    else:
        acquired = _parse(mine.get("acquired_at", "")) or now
        verdict = "confirmed" if (now - acquired).total_seconds() >= settle else "winning_unsettled"
    return {"name": name, "owner": owner, "verdict": verdict, "holder": state["holder"], "contenders": state["contenders"], "settle_seconds": settle}


def list_locks(root: Path, now: dt.datetime | None = None) -> list[dict]:
    now = now or _now()
    base = root / LOCKS_DIR
    out = []
    if base.is_symlink() or not base.is_dir():
        return out
    for directory in sorted(p for p in base.iterdir() if not p.is_symlink() and p.is_dir()):
        records = _read_records(directory)
        if not records:
            continue
        name = next((str(r.get("lock")) for r in records if r.get("lock")), directory.name)
        state = _evaluate_records(name, directory.name, records, now)
        out.append({"name": name, "state": state["state"], "holder": state["holder"], "contenders": state["contenders"], "records": len(records)})
    return out


def _require_approval(apply: bool) -> None:
    if apply and os.environ.get("MEMORY_OPERATOR_APPROVED") != "1":
        raise PermissionError("--apply requires MEMORY_OPERATOR_APPROVED=1")


def main(argv: list[str] | None = None) -> int:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument("--vault", "--root", dest="vault", default=argparse.SUPPRESS)

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    sub = ap.add_subparsers(dest="command", required=True)
    for cmd in ("status", "list", "acquire", "verify", "release", "complete"):
        p = sub.add_parser(cmd, parents=[sub_common])
        p.add_argument("--json", action="store_true")
        if cmd == "list":
            continue
        p.add_argument("--name", required=True)
        if cmd in {"acquire", "verify", "release", "complete"}:
            p.add_argument("--agent-id", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
            p.add_argument("--device-id", default=os.environ.get("OBSIDIAN_DEVICE_ID", ""))
        if cmd == "acquire":
            p.add_argument("--ttl", type=int, default=DEFAULT_TTL)
            p.add_argument("--note", default="")
        if cmd == "verify":
            p.add_argument("--settle", type=int, default=DEFAULT_SETTLE)
        if cmd in {"acquire", "release", "complete"}:
            p.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.vault).expanduser().resolve()
    try:
        if args.command == "list":
            result: object = list_locks(root)
        elif args.command == "status":
            result = lock_state(root, args.name)
        else:
            ident = {"agent_id": args.agent_id, "device_id": args.device_id}
            if args.command == "acquire":
                _require_approval(args.apply)
                result = acquire(root, args.name, ttl=args.ttl, note=args.note, apply=args.apply, **ident)
            elif args.command == "verify":
                result = verify(root, args.name, settle=args.settle, **ident)
            elif args.command == "release":
                _require_approval(args.apply)
                result = release(root, args.name, apply=args.apply, **ident)
            else:
                _require_approval(args.apply)
                result = complete(root, args.name, apply=args.apply, **ident)
    except LockHeld as exc:
        print(f"HELD: {exc}", file=sys.stderr)
        return 3
    except (LockError, PermissionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.json or not isinstance(result, (list, dict)):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "list":
        print("# Vault locks (sync-file mode)\n")
        print(markdown_table(["name", "state", "holder", "contenders", "records"], [[r["name"], r["state"], r["holder"] or "", ", ".join(r["contenders"]), r["records"]] for r in result]) if result else "No locks.")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "verify" and isinstance(result, dict) and result.get("verdict") == "lost":
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
