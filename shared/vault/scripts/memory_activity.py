#!/usr/bin/env python3
"""Runtime-local activity events and approval-gated shared publication."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path, PurePosixPath

from promotion import ChangeSpec, Evidence, create_proposal, default_runtime_root, ensure_runtime_root, proposal_status
import vault_lock

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


SCHEMA_VERSION = 1
RAW_EVENTS = Path("memory-activity/events.jsonl")
KINDS = {"decision", "artifact", "handoff", "lesson_candidate"}
VISIBILITIES = {"private", "shared"}
EVENT_FIELDS = {
    "schema_version", "event_id", "occurred_at", "agent_id", "device_id",
    "session_id", "task_id", "kind", "summary", "refs", "visibility",
}
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----", re.IGNORECASE),
    re.compile(r"\b(?:password|passwd|pwd|token|api[_-]?key|secret|access[_-]?key)\s*[:=]\s*[^\s,;]+", re.IGNORECASE),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[A-Z0-9]{16})\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
]


def _reject_secrets(value: str) -> None:
    if any(pattern.search(value) for pattern in SECRET_PATTERNS):
        raise ValueError("secret material is forbidden in activity summaries and refs")


def build_event(
    *,
    occurred_at: str,
    agent_id: str,
    device_id: str,
    session_id: str,
    task_id: str,
    kind: str,
    summary: str,
    refs: list[str] | None = None,
    visibility: str = "private",
) -> dict:
    identifiers = [occurred_at, agent_id, device_id, session_id, task_id]
    if any(not isinstance(value, str) or not value.strip() for value in identifiers):
        raise ValueError("event timestamps and identity fields must be non-empty strings")
    if kind not in KINDS:
        raise ValueError(f"invalid activity kind: {kind}")
    if visibility not in VISIBILITIES:
        raise ValueError(f"invalid activity visibility: {visibility}")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("activity summary must be a non-empty string")
    if not isinstance(refs if refs is not None else [], list) or any(
        not isinstance(ref, str) or not ref.strip() for ref in refs or []
    ):
        raise ValueError("activity refs must be a list of non-empty strings")
    _reject_secrets(summary)
    for ref in refs or []:
        _reject_secrets(ref)
    event = {
        "schema_version": SCHEMA_VERSION,
        "occurred_at": occurred_at,
        "agent_id": agent_id,
        "device_id": device_id,
        "session_id": session_id,
        "task_id": task_id,
        "kind": kind,
        "summary": summary,
        "refs": list(refs or []),
        "visibility": visibility,
    }
    canonical = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    event["event_id"] = "evt_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {
        "schema_version": event["schema_version"],
        "event_id": event["event_id"],
        **{key: value for key, value in event.items() if key not in ("schema_version", "event_id")},
    }


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _acquire_lock(lock_path: Path, timeout: float = 5.0) -> int:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is not None:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise RuntimeError(f"activity lock timeout: {lock_path}")
                time.sleep(0.01)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.write(fd, str(os.getpid()).encode("ascii"))
            return fd
        except FileExistsError:
            try:
                raw_pid = lock_path.read_text(encoding="utf-8").strip()
                holder_pid = int(raw_pid) if raw_pid.isdigit() else 0
                stale_age = time.time() - lock_path.stat().st_mtime > max(timeout, 30.0)
                if (holder_pid and not _pid_alive(holder_pid)) or (not holder_pid and stale_age):
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError(f"activity lock timeout: {lock_path}")
            time.sleep(0.01)


def _release_lock(descriptor: int, lock_path: Path) -> None:
    if fcntl is not None:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)
    else:
        try:
            os.close(descriptor)
        finally:
            lock_path.unlink(missing_ok=True)


def record_event(event: dict, *, runtime_root: Path, apply: bool = False) -> dict:
    if set(event) != EVENT_FIELDS:
        raise ValueError("event must contain exactly the schema_version=1 activity fields")
    expected = build_event(
        occurred_at=event["occurred_at"],
        agent_id=event["agent_id"],
        device_id=event["device_id"],
        session_id=event["session_id"],
        task_id=event["task_id"],
        kind=event["kind"],
        summary=event["summary"],
        refs=event["refs"],
        visibility=event["visibility"],
    )
    if event != expected:
        raise ValueError("event_id does not match the activity content")
    if apply:
        path = runtime_root / RAW_EVENTS
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(".lock")
        descriptor = _acquire_lock(lock_path)
        try:
            if any(row.get("event_id") == event["event_id"] for row in _read_jsonl(path)):
                return event
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        finally:
            _release_lock(descriptor, lock_path)
    return event


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _event_by_id(runtime_root: Path, event_id: str, vault_root: Path | None = None) -> dict:
    for event in _read_jsonl(runtime_root / RAW_EVENTS):
        if event.get("event_id") == event_id:
            return event
    if vault_root is not None:
        # Handoffs published from another device only exist in the synced shared log.
        for event in _read_jsonl(_shared_activity_target(vault_root)):
            if event.get("event_id") == event_id and set(event) == EVENT_FIELDS:
                return event
    raise ValueError(f"unknown activity event: {event_id}")


def _evidence(vault_root: Path, refs: list[str]) -> Evidence:
    if not refs:
        raise ValueError("publish requires at least one vault evidence ref")
    ref = refs[0]
    source_path, separator, line_text = ref.rpartition("#L")
    if not separator:
        source_path, line_text = ref, "1"
    pure = PurePosixPath(source_path)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError(f"unsafe evidence ref: {source_path}")
    try:
        line_number = int(line_text)
    except ValueError as exc:
        raise ValueError(f"invalid evidence line ref: {ref}") from exc
    source = vault_root / Path(*pure.parts)
    cursor = vault_root
    for part in pure.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"evidence path contains a symlink: {source_path}")
    resolved = source.resolve()
    if vault_root.resolve() not in resolved.parents:
        raise ValueError(f"evidence source escapes vault: {source_path}")
    if not source.is_file():
        raise ValueError(f"evidence source missing: {source_path}")
    lines = source.read_text(encoding="utf-8").splitlines()
    if line_number < 1 or line_number > len(lines):
        raise ValueError(f"evidence line out of range: {ref}")
    quote = lines[line_number - 1]
    _reject_secrets(quote)
    return Evidence(source_path=source_path, line=line_number, quote=quote)


def _proposal_is_active(runtime_root: Path, proposal: dict, current_target_sha: str | None = None) -> bool:
    pid = proposal.get("proposal_id")
    if not isinstance(pid, str) or not pid:
        return False
    try:
        status = proposal_status(runtime_root, pid)
    except Exception:
        return False
    if status == "applied":
        return True
    if status not in {"pending", "approved"}:
        return False
    expires_raw = str(proposal.get("expires_at") or "")
    if expires_raw:
        try:
            expiry = dt.datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
            if dt.datetime.now(dt.timezone.utc) > expiry:
                return False
        except ValueError:
            pass
    if status in {"pending", "approved"} and current_target_sha is not None:
        for change in proposal.get("changes", []):
            expected = change.get("expected_sha256")
            if expected != current_target_sha:
                return False
    return True


def _publication_ids(runtime_root: Path, current_target_sha: str | None = None) -> set[str]:
    ids: set[str] = set()
    proposal_states: dict[str, bool] = {}
    proposals = runtime_root / "proposals"
    if proposals.is_dir():
        for path in proposals.glob("*.json"):
            try:
                proposal = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if proposal.get("kind") != "memory_activity":
                continue
            pid = str(proposal.get("proposal_id") or "")
            active = _proposal_is_active(runtime_root, proposal, current_target_sha)
            if pid:
                proposal_states[pid] = active
            if not active:
                continue
            for change in proposal.get("changes", []):
                for line in change.get("new_text", "").splitlines():
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if row.get("event_id"):
                        ids.add(row["event_id"])
    for row in _read_jsonl(runtime_root / "memory-activity/publications.jsonl"):
        event_id = row.get("event_id")
        if not event_id:
            continue
        pid = row.get("proposal_id")
        if isinstance(pid, str) and pid in proposal_states:
            if proposal_states[pid]:
                ids.add(event_id)
        elif not pid or row.get("status") == "applied":
            ids.add(event_id)
    return ids


def _shared_activity_target(vault_root: Path) -> Path:
    relative = PurePosixPath("12-shared/memory_activity.jsonl")
    cursor = vault_root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("shared activity path contains a symlink")
    target = vault_root / Path(*relative.parts)
    if vault_root.resolve() not in target.resolve().parents:
        raise ValueError("shared activity path escapes vault")
    return target


def publish_event(
    *, vault_root: Path, runtime_root: Path, event_id: str, apply: bool = False,
) -> dict:
    event = _event_by_id(runtime_root, event_id)
    if event["visibility"] != "shared":
        raise PermissionError("private events cannot be published to shared memory")
    target = _shared_activity_target(vault_root)
    old_bytes = target.read_bytes() if target.exists() else b""
    old_sha = hashlib.sha256(old_bytes).hexdigest() if target.exists() else None
    if event_id in _publication_ids(runtime_root, old_sha):
        raise ValueError(f"duplicate publish rejected: {event_id}")
    old_text = old_bytes.decode("utf-8")
    shared_ids = {row.get("event_id") for row in _read_jsonl(target)}
    if event_id in shared_ids:
        raise ValueError(f"duplicate publish rejected: {event_id}")
    separator = "" if not old_text or old_text.endswith("\n") else "\n"
    new_text = old_text + separator + json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
    spec = ChangeSpec(
        target_path="12-shared/memory_activity.jsonl",
        new_text=new_text,
        description=f"append approved activity event {event_id}",
        expected_sha256=old_sha,
        expect_missing=not target.exists(),
    )
    evidence = _evidence(vault_root, event["refs"])
    preview = {
        "status": "dry-run",
        "event": event,
        "changes": [{
            "target_path": spec.target_path,
            "description": spec.description,
            "expected_sha256": old_sha,
            "old_text": old_text,
            "new_text": new_text,
        }],
        "evidence": [evidence.__dict__],
    }
    if not apply:
        return preview
    publication_path = runtime_root / "memory-activity/publications.jsonl"
    publication_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = publication_path.with_suffix(".lock")
    descriptor = _acquire_lock(lock_path)
    try:
        current_bytes = target.read_bytes() if target.exists() else b""
        current_sha = hashlib.sha256(current_bytes).hexdigest() if target.exists() else None
        if event_id in _publication_ids(runtime_root, current_sha):
            raise ValueError(f"duplicate publish rejected: {event_id}")
        proposal = create_proposal(
            vault_root=vault_root,
            runtime_root=runtime_root,
            kind="memory_activity",
            agent_id=event["agent_id"],
            changes=[spec],
            evidence=[evidence],
            risk="append one reviewed activity summary and refs; no transcript or tool output",
            verification=["verify shared activity contains exactly one event after approved apply"],
        )
        publication = {"event_id": event_id, "proposal_id": proposal["proposal_id"], "status": "proposed"}
        with publication_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(publication, ensure_ascii=False, sort_keys=True) + "\n")
        return {"status": "proposed", "event": event, "proposal": proposal}
    finally:
        _release_lock(descriptor, lock_path)


def list_events(
    *, runtime_root: Path, kind: str | None = None, visibility: str | None = None,
) -> list[dict]:
    events = _read_jsonl(runtime_root / RAW_EVENTS)
    return [
        event for event in events
        if (kind is None or event.get("kind") == kind)
        and (visibility is None or event.get("visibility") == visibility)
    ]


HANDOFF_CLAIM_TTL = 7 * 24 * 3600


def handoff_lock_name(event_id: str) -> str:
    return f"handoff:{event_id}"


def claim_handoff(
    *, runtime_root: Path, event_id: str, agent_id: str, apply: bool = False,
    vault_root: Path | None = None, device_id: str = "", ttl: int = HANDOFF_CLAIM_TTL,
    distributed: bool | None = None,
) -> dict:
    """Claim a handoff once.

    Runtime-local claim-once always applies. When `vault_root` and `device_id` are given and
    `distributed` is not False, the claim is also published as a cross-device lease in
    12-shared/locks (vault_lock.py, sync-file mode).
    """
    event = _event_by_id(runtime_root, event_id, vault_root)
    if event["kind"] != "handoff":
        raise ValueError("only kind=handoff events can be claimed")
    lifecycle_path = runtime_root / "memory-activity/handoff-lifecycle.jsonl"
    if distributed is None:
        distributed = vault_root is not None and bool(device_id)
    else:
        distributed = bool(distributed and vault_root is not None and device_id)
    lock_name = handoff_lock_name(event_id)

    def existing_claim() -> dict | None:
        return next(
            (row for row in _read_jsonl(lifecycle_path) if row.get("event_id") == event_id and row.get("status") in {"claimed", "completed"}),
            None,
        )

    def remote_holder() -> str | None:
        if not distributed:
            return None
        holder = vault_lock.lock_state(vault_root, lock_name)["holder"]
        return holder if holder and holder != vault_lock.owner_key(agent_id, device_id) else None

    claimed = existing_claim()
    if claimed:
        raise RuntimeError(f"handoff already claimed: {event_id}")
    holder = remote_holder()
    if holder:
        raise RuntimeError(f"handoff already claimed on another device by {holder}: {event_id}")
    if not apply:
        return {"status": "dry-run", "event": event, "agent_id": agent_id, "distributed_lock": lock_name if distributed else None}

    lifecycle_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = lifecycle_path.with_suffix(".lock")
    descriptor = _acquire_lock(lock_path)
    lease = None
    try:
        claimed = existing_claim()
        if claimed:
            raise RuntimeError(f"handoff already claimed: {event_id}")
        if distributed:
            try:
                lease = vault_lock.acquire(
                    vault_root, lock_name, agent_id=agent_id, device_id=device_id, ttl=ttl,
                    note=f"handoff claim {event_id}", apply=True,
                )["record"]
            except vault_lock.LockHeld as exc:
                raise RuntimeError(f"handoff already claimed on another device: {exc}") from exc
        record = {
            "schema_version": SCHEMA_VERSION,
            "event_id": event_id,
            "status": "claimed",
            "agent_id": agent_id,
            "claimed_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        if lease:
            record["device_id"] = device_id
            record["distributed_lock"] = lock_name
            record["lease_expires_at"] = lease["lease_expires_at"]
        try:
            with lifecycle_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        except Exception:
            if lease and vault_root is not None:
                try:
                    vault_lock.release(vault_root, lock_name, agent_id=agent_id, device_id=device_id, apply=True)
                except Exception:
                    pass
            raise
        if lease:
            record = {**record, "confirmed": False, "next": f"after sync run: vault_lock.py verify --name {lock_name}"}
        return record
    finally:
        _release_lock(descriptor, lock_path)


def complete_handoff(
    *, vault_root: Path, event_id: str, agent_id: str, device_id: str, apply: bool = False,
    runtime_root: Path | None = None,
) -> dict:
    """Mark a claimed handoff done in the shared lease so it never expires back to free."""
    if runtime_root is not None:
        event = _event_by_id(runtime_root, event_id, vault_root)
    elif _shared_activity_target(vault_root).is_file():
        event = _event_by_id(vault_root / ".no-local-runtime", event_id, vault_root)
    else:
        event = None
    if event is not None and event.get("kind") != "handoff":
        raise ValueError("only kind=handoff events can be completed")
    result = vault_lock.complete(vault_root, handoff_lock_name(event_id), agent_id=agent_id, device_id=device_id, apply=apply)
    if apply and runtime_root is not None:
        lifecycle_path = runtime_root / "memory-activity/handoff-lifecycle.jsonl"
        lifecycle_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = lifecycle_path.with_suffix(".lock")
        descriptor = _acquire_lock(lock_path)
        try:
            done_record = {
                "schema_version": SCHEMA_VERSION,
                "event_id": event_id,
                "status": "completed",
                "agent_id": agent_id,
                "device_id": device_id,
                "completed_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            }
            with lifecycle_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(done_record, ensure_ascii=False, sort_keys=True) + "\n")
        finally:
            _release_lock(descriptor, lock_path)
    return result


def _require_approval(apply: bool) -> None:
    if apply and os.environ.get("MEMORY_OPERATOR_APPROVED") != "1":
        raise PermissionError("--apply requires MEMORY_OPERATOR_APPROVED=1")


def _print_result(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        status = result.get("status", "ok")
        print(f"status: {status}")
        if "event" in result:
            print(f"event_id: {result['event']['event_id']}")
        if "proposal" in result:
            print(f"proposal_id: {result['proposal']['proposal_id']}")
        if "events" in result:
            for event in result["events"]:
                print(f"{event['event_id']}\t{event['kind']}\t{event['summary']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", "--root", dest="vault", default=str(Path.cwd()))
    parser.add_argument("--runtime", "--runtime-root", dest="runtime", help="runtime-local private state directory")
    subparsers = parser.add_subparsers(dest="command", required=True)

    record = subparsers.add_parser("record")
    record.add_argument("--occurred-at")
    record.add_argument("--agent-id", required=True)
    record.add_argument("--device-id", required=True)
    record.add_argument("--session-id", required=True)
    record.add_argument("--task-id", required=True)
    record.add_argument("--kind", choices=["decision", "artifact", "handoff", "lesson_candidate"], required=True)
    record.add_argument("--summary", required=True)
    record.add_argument("--ref", action="append", default=[])
    record.add_argument("--visibility", choices=["private", "shared"], default="private")
    record.add_argument("--apply", action="store_true")
    record.add_argument("--json", action="store_true")

    publish = subparsers.add_parser("publish")
    publish.add_argument("--event-id", required=True)
    publish.add_argument("--apply", action="store_true")
    publish.add_argument("--json", action="store_true")

    listing = subparsers.add_parser("list")
    listing.add_argument("--kind", choices=["decision", "artifact", "handoff", "lesson_candidate"])
    listing.add_argument("--visibility", choices=["private", "shared"])
    listing.add_argument("--json", action="store_true")

    claim = subparsers.add_parser("claim")
    claim.add_argument("--event-id", required=True)
    claim.add_argument("--agent-id", required=True)
    claim.add_argument("--device-id", default=os.environ.get("OBSIDIAN_DEVICE_ID", ""),
                       help="publish a cross-device lease in 12-shared/locks (default: $OBSIDIAN_DEVICE_ID)")
    claim.add_argument("--local-only", action="store_true", help="skip the cross-device lease")
    claim.add_argument("--ttl", type=int, default=HANDOFF_CLAIM_TTL)
    claim.add_argument("--apply", action="store_true")
    claim.add_argument("--json", action="store_true")

    complete = subparsers.add_parser("complete")
    complete.add_argument("--event-id", required=True)
    complete.add_argument("--agent-id", required=True)
    complete.add_argument("--device-id", default=os.environ.get("OBSIDIAN_DEVICE_ID", ""))
    complete.add_argument("--apply", action="store_true")
    complete.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    vault_root = Path(args.vault).expanduser().resolve()
    runtime_root = Path(args.runtime).expanduser().resolve() if args.runtime else default_runtime_root(vault_root)
    try:
        runtime_root = ensure_runtime_root(vault_root, runtime_root)
        if args.command == "record":
            _require_approval(args.apply)
            event = build_event(
                occurred_at=args.occurred_at or dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                agent_id=args.agent_id,
                device_id=args.device_id,
                session_id=args.session_id,
                task_id=args.task_id,
                kind=args.kind,
                summary=args.summary,
                refs=args.ref,
                visibility=args.visibility,
            )
            record_event(event, runtime_root=runtime_root, apply=args.apply)
            result = {"status": "recorded" if args.apply else "dry-run", "event": event}
        elif args.command == "publish":
            _require_approval(args.apply)
            result = publish_event(
                vault_root=vault_root, runtime_root=runtime_root, event_id=args.event_id, apply=args.apply,
            )
        elif args.command == "list":
            events = list_events(runtime_root=runtime_root, kind=args.kind, visibility=args.visibility)
            result = {"status": "ok", "count": len(events), "events": events}
        elif args.command == "complete":
            _require_approval(args.apply)
            result = complete_handoff(
                vault_root=vault_root, event_id=args.event_id, agent_id=args.agent_id,
                device_id=args.device_id, apply=args.apply, runtime_root=runtime_root,
            )
        else:
            _require_approval(args.apply)
            distributed = not args.local_only and bool(args.device_id)
            result = claim_handoff(
                runtime_root=runtime_root, event_id=args.event_id, agent_id=args.agent_id, apply=args.apply,
                vault_root=vault_root, device_id=args.device_id if distributed else "",
                ttl=args.ttl, distributed=distributed,
            )
    except (ValueError, PermissionError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    _print_result(result, args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
