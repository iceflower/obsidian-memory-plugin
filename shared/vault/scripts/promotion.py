#!/usr/bin/env python3
"""Approval-gated canonical change proposals for Obsidian Memory."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import vault_lock
from _operator_utils import CANONICAL_TOP_DIRS, load_json, resolve_private_root, validate_agent_id

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]


SCHEMA_VERSION = 1


class ProposalError(RuntimeError):
    """A proposal cannot be created or advanced safely."""


@dataclass(frozen=True)
class ChangeSpec:
    target_path: str
    new_text: str
    description: str = ""
    expected_sha256: str | None = None
    expect_missing: bool = False
    append_text: str | None = None


@dataclass(frozen=True)
class Evidence:
    source_path: str
    line: int
    quote: str


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def default_runtime_root(vault_root: Path) -> Path:
    override = os.environ.get("OBSIDIAN_MEMORY_RUNTIME_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    vault_key = hashlib.sha256(str(vault_root.expanduser().resolve()).encode("utf-8")).hexdigest()[:16]
    return Path.home() / ".obsidian-memory" / "runtime" / vault_key


def ensure_runtime_root(vault_root: Path, runtime_root: Path) -> Path:
    vault = vault_root.expanduser().resolve()
    runtime = runtime_root.expanduser().resolve()
    if runtime == vault or vault in runtime.parents:
        raise ProposalError("runtime root must be outside the vault")
    return runtime


def _relative_file(root: Path, relative: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ProposalError(f"unsafe relative path: {relative}")
    root = root.resolve()
    cursor = root
    for part in pure.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ProposalError(f"path contains a symlink component: {relative}")
    target = (root / Path(*pure.parts)).resolve()
    if target != root and root not in target.parents:
        raise ProposalError(f"path escapes root: {relative}")
    return target


def _evidence_dict(vault_root: Path, item: Evidence) -> dict:
    source = _relative_file(vault_root, item.source_path)
    if not source.is_file():
        raise ProposalError(f"evidence source missing: {item.source_path}")
    lines = source.read_text(encoding="utf-8").splitlines()
    if item.line < 1 or item.line > len(lines):
        raise ProposalError(f"evidence line out of range: {item.source_path}:{item.line}")
    if not item.quote or item.quote not in lines[item.line - 1]:
        raise ProposalError(f"verbatim quote mismatch: {item.source_path}:{item.line}")
    return {"source_path": item.source_path, "line": item.line, "quote": item.quote}


def _change_dict(vault_root: Path, item: ChangeSpec) -> dict:
    target = _relative_file(vault_root, item.target_path)
    old_bytes = target.read_bytes() if target.exists() else b""
    actual_sha256 = _sha(old_bytes) if target.exists() else None
    if item.expect_missing and target.exists():
        raise ProposalError(f"target unexpectedly exists: {item.target_path}")
    if item.expected_sha256 is not None and actual_sha256 != item.expected_sha256:
        raise ProposalError(f"target changed before proposal creation: {item.target_path}")
    old_text = old_bytes.decode("utf-8") if target.exists() else ""
    diff = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            item.new_text.splitlines(keepends=True),
            fromfile=f"a/{item.target_path}",
            tofile=f"b/{item.target_path}",
        )
    )
    out = {
        "target_path": item.target_path,
        "description": item.description,
        "expected_sha256": actual_sha256,
        "old_text": old_text,
        "new_text": item.new_text,
        "unified_diff": diff,
    }
    if item.append_text is not None:
        if not item.append_text:
            raise ProposalError(f"append_text must be non-empty for {item.target_path}")
        out["append_text"] = item.append_text
    return out


def create_proposal(
    *,
    vault_root: Path,
    runtime_root: Path,
    kind: str,
    agent_id: str,
    changes: list[ChangeSpec],
    evidence: list[Evidence],
    risk: str,
    verification: list[str],
    rollback: str = "restore old_text for every target and remove newly created targets",
    expires_at: str | None = None,
    metadata: dict | None = None,
) -> dict:
    ensure_runtime_root(vault_root, runtime_root)
    if not kind or not agent_id:
        raise ProposalError("kind and agent_id are required")
    try:
        agent_id = validate_agent_id(agent_id)
    except ValueError as exc:
        raise ProposalError(str(exc)) from exc
    if not changes:
        raise ProposalError("at least one canonical change is required")
    if not evidence:
        raise ProposalError("at least one source evidence item is required")
    seen_targets: set[str] = set()
    for item in changes:
        norm_target = PurePosixPath(str(item.target_path or "")).as_posix()
        if norm_target in seen_targets:
            raise ProposalError(f"duplicate target_path in proposal: {item.target_path}")
        seen_targets.add(norm_target)
    proposal_id = f"prop_{uuid.uuid4().hex[:16]}"
    created_at = _now()
    if expires_at is None:
        expires_at = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7)).isoformat().replace("+00:00", "Z")
    try:
        expiry = dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ProposalError(f"invalid expires_at: {expires_at}") from exc
    if expiry.tzinfo is None:
        raise ProposalError("expires_at must include a timezone")
    proposal = {
        "schema_version": SCHEMA_VERSION,
        "proposal_id": proposal_id,
        "kind": kind,
        "agent_id": agent_id,
        "created_at": created_at,
        "expires_at": expires_at,
        "status": "pending",
        "changes": [_change_dict(vault_root, item) for item in changes],
        "evidence": [_evidence_dict(vault_root, item) for item in evidence],
        "risk": risk,
        "rollback": rollback,
        "verification": verification,
    }
    if metadata is not None:
        proposal["metadata"] = metadata
    destination = runtime_root / "proposals" / f"{proposal_id}.json"
    payload = json.dumps(proposal, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(destination, payload.encode("utf-8"), proposal_id)
    destination.chmod(0o444)
    return proposal


def _validate_proposal_id(proposal_id: str) -> None:
    if not re.fullmatch(r"prop_[a-f0-9]{16}", proposal_id):
        raise ProposalError(f"invalid proposal id: {proposal_id}")


def _load(runtime_root: Path, proposal_id: str) -> dict:
    _validate_proposal_id(proposal_id)
    path = runtime_root / "proposals" / f"{proposal_id}.json"
    if not path.is_file():
        raise ProposalError(f"proposal not found: {proposal_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def _lifecycle(runtime_root: Path, proposal_id: str) -> list[dict]:
    _validate_proposal_id(proposal_id)
    path = runtime_root / "promotion-records" / f"{proposal_id}.jsonl"
    if not path.exists():
        return []
    records: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            records.append(item)
    return records


def _append_lifecycle(runtime_root: Path, proposal_id: str, record: dict) -> None:
    _validate_proposal_id(proposal_id)
    path = runtime_root / "promotion-records" / f"{proposal_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def approve_proposal(
    *,
    runtime_root: Path,
    proposal_id: str,
    operator_approved: bool,
    note: str = "",
) -> dict:
    if not operator_approved:
        raise ProposalError("explicit operator approval is required")
    proposal = _load(runtime_root, proposal_id)
    records = _lifecycle(runtime_root, proposal_id)
    status = records[-1]["status"] if records else "pending"
    if status != "pending":
        raise ProposalError(f"only a pending proposal can be approved, got {status}")
    destination = runtime_root / "approvals" / f"{proposal_id}.json"
    if destination.exists():
        raise ProposalError(f"approval already exists: {proposal_id}")
    proposal_path = runtime_root / "proposals" / f"{proposal_id}.json"
    approval = {
        "schema_version": SCHEMA_VERSION,
        "proposal_id": proposal_id,
        "proposal_sha256": _sha(proposal_path.read_bytes()),
        "approved_at": _now(),
        "note": note,
    }
    payload = json.dumps(approval, ensure_ascii=False, indent=2) + "\n"
    approval["approval_sha256"] = _sha(payload.encode("utf-8"))
    payload = json.dumps(approval, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(destination, payload.encode("utf-8"), f"{proposal_id}.approve")
    destination.chmod(0o444)
    _append_lifecycle(runtime_root, proposal_id, {"status": "approved", "at": _now(), "proposal_sha256": approval["proposal_sha256"], "approval_sha256": approval["approval_sha256"]})
    return approval


def proposal_status(runtime_root: Path, proposal_id: str) -> str:
    records = _lifecycle(runtime_root, proposal_id)
    return records[-1]["status"] if records else "pending"


def reject_proposal(
    *,
    runtime_root: Path,
    proposal_id: str,
    operator_approved: bool,
    reason: str,
) -> dict:
    if not operator_approved:
        raise ProposalError("explicit operator approval is required to reject a proposal")
    _load(runtime_root, proposal_id)
    status = proposal_status(runtime_root, proposal_id)
    if status != "pending":
        raise ProposalError(f"only a pending proposal can be rejected, got {status}")
    if not reason.strip():
        raise ProposalError("a rejection reason is required")
    record = {"status": "rejected", "at": _now(), "reason": reason.strip()}
    _append_lifecycle(runtime_root, proposal_id, record)
    return record


def _atomic_write(target: Path, data: bytes, label: str) -> None:
    if target.is_symlink():
        raise ProposalError(f"target is a symlink: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.{label}.", suffix=".tmp", dir=target.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        if target.exists() and not target.is_symlink():
            os.chmod(temporary, target.stat().st_mode)
        os.replace(temporary, target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_lock_pid(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None
    if not text:
        return None
    first = text.splitlines()[0].strip()
    try:
        return int(first)
    except ValueError:
        return None


@contextlib.contextmanager
def ledger_lock(
    vault_root: Path,
    runtime_root: Path,
    *,
    agent_id: str,
    lock_name: str = "wiki-promote-state",
    ttl: int = 60,
    note: str = "",
    timeout: float = 5.0,
):
    resolved_vault = vault_root.expanduser().resolve()
    runtime = ensure_runtime_root(resolved_vault, runtime_root)
    lock_dir = runtime / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    local_lock = lock_dir / f"{vault_lock.lock_slug(lock_name)}.lock"
    if local_lock.is_symlink():
        raise ProposalError(f"promotion ledger local lock is a symlink: {local_lock}")
    deadline = time.monotonic() + timeout
    fd: int | None = None
    used_excl = False
    open_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    while True:
        if fcntl is not None:
            fd = os.open(local_lock, open_flags, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
                break
            except OSError:
                os.close(fd)
                fd = None
                if time.monotonic() >= deadline:
                    raise ProposalError(f"promotion ledger local lock timeout: {lock_name}")
                time.sleep(0.01)
        else:
            try:
                fd = os.open(local_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
                used_excl = True
                break
            except FileExistsError:
                pid = _read_lock_pid(local_lock)
                if pid is not None and not _pid_alive(pid):
                    local_lock.unlink(missing_ok=True)
                    continue
                if time.monotonic() >= deadline:
                    raise ProposalError(f"promotion ledger local lock timeout: {lock_name}")
                time.sleep(0.01)
    safe_agent = re.sub(r"[^A-Za-z0-9._-]+", "-", str(agent_id or "")).strip("-.") or "agent"
    raw_dev = os.environ.get("OBSIDIAN_DEVICE_ID") or "local"
    device_id = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_dev).strip("-.") or "local"
    lease_acquired = False
    try:
        try:
            lease = vault_lock.acquire(
                resolved_vault,
                lock_name,
                agent_id=safe_agent,
                device_id=device_id,
                ttl=ttl,
                note=note,
                apply=True,
            )
            lease_acquired = lease.get("status") in {"acquired", "renewed"}
        except vault_lock.LockError as exc:
            raise ProposalError(f"promotion state ledger is locked: {exc}") from exc
        yield
    finally:
        if lease_acquired:
            try:
                vault_lock.release(
                    resolved_vault,
                    lock_name,
                    agent_id=safe_agent,
                    device_id=device_id,
                    apply=True,
                )
            except vault_lock.LockError:
                pass
        if fd is not None:
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)
        if used_excl:
            local_lock.unlink(missing_ok=True)


def apply_proposal(
    *,
    vault_root: Path,
    runtime_root: Path,
    proposal_id: str,
    operator_approved: bool,
) -> dict:
    if not operator_approved:
        raise ProposalError("explicit operator approval is required for canonical apply")
    ensure_runtime_root(vault_root, runtime_root)
    proposal = _load(runtime_root, proposal_id)
    records = _lifecycle(runtime_root, proposal_id)
    status = records[-1]["status"] if records else "pending"
    if status != "approved":
        raise ProposalError(f"only an approved pending proposal can be applied, got {status}")
    try:
        expires_at = dt.datetime.fromisoformat(proposal["expires_at"].replace("Z", "+00:00"))
    except (KeyError, ValueError) as exc:
        raise ProposalError("proposal expires_at is invalid") from exc
    if expires_at.tzinfo is None or expires_at <= dt.datetime.now(dt.timezone.utc):
        raise ProposalError("proposal is expired; create a fresh proposal")
    approval_path = runtime_root / "approvals" / f"{proposal_id}.json"
    if not approval_path.is_file():
        raise ProposalError("approval manifest is missing")
    approval = json.loads(approval_path.read_text(encoding="utf-8"))
    approval_payload = {
        key: approval.get(key)
        for key in ("schema_version", "proposal_id", "proposal_sha256", "approved_at", "note")
    }
    canonical_approval = json.dumps(approval_payload, ensure_ascii=False, indent=2) + "\n"
    if approval.get("approval_sha256") != _sha(canonical_approval.encode("utf-8")):
        raise ProposalError("approval manifest hash is invalid")
    approved_record = records[-1]
    if approved_record.get("approval_sha256") != approval.get("approval_sha256"):
        raise ProposalError("approval does not match the approved lifecycle record")
    proposal_path = runtime_root / "proposals" / f"{proposal_id}.json"
    proposal_sha256 = _sha(proposal_path.read_bytes())
    if approval["proposal_sha256"] != proposal_sha256:
        raise ProposalError("approval does not match the immutable proposal")
    if approved_record.get("proposal_sha256", proposal_sha256) != proposal_sha256:
        raise ProposalError("approved lifecycle record does not match the proposal")

    has_append = any(change.get("append_text") is not None for change in proposal["changes"])
    resolved_vault = vault_root.expanduser().resolve()
    try:
        prop_agent = validate_agent_id(str(proposal["agent_id"]))
    except ValueError as exc:
        raise ProposalError(str(exc)) from exc
    allowed_prefixes = {f"12-{prop_agent}"}
    try:
        own_priv_path = resolve_private_root(resolved_vault, prop_agent)
        own_priv_rel = own_priv_path.relative_to(resolved_vault).as_posix().rstrip("/")
        if own_priv_rel:
            allowed_prefixes.add(own_priv_rel)
    except ValueError as exc:
        raise ProposalError(str(exc)) from exc
    canonical_casefold = {d.casefold() for d in CANONICAL_TOP_DIRS}
    other_prefixes: set[str] = set()
    routing = load_json(resolved_vault / "12-shared/memory_routing.json")
    agents_map = routing.get("agents") if isinstance(routing, dict) else None
    if isinstance(agents_map, dict):
        for other_aid, info in agents_map.items():
            if other_aid == prop_agent or not isinstance(info, dict):
                continue
            raw_other = str(info.get("vault_private_root") or "").strip().strip("/")
            if "\\" in raw_other:
                continue
            other_pure = PurePosixPath(raw_other)
            if (
                raw_other
                and not other_pure.is_absolute()
                and ".." not in other_pure.parts
                and other_pure.parts
                and other_pure.parts[0].casefold() not in canonical_casefold
                and other_pure.as_posix().rstrip("/") != "."
            ):
                other_prefixes.add(other_pure.as_posix())

    def _matches_prefix(path_rel: str, prefix: str) -> bool:
        return path_rel == prefix or path_rel.startswith(f"{prefix}/")

    targets = []
    seen_apply_targets: set[str] = set()
    lock_ctx = (
        ledger_lock(vault_root, runtime_root, agent_id=prop_agent, note=f"apply {proposal_id}")
        if has_append
        else contextlib.nullcontext()
    )
    with lock_ctx:
        for change in proposal["changes"]:
            relative = change["target_path"]
            pure = PurePosixPath(relative)
            if pure.is_absolute() or ".." in pure.parts or not pure.parts:
                raise ProposalError(f"unsafe canonical target: {relative}")
            parts = pure.parts
            relative = pure.as_posix()
            if relative in seen_apply_targets:
                raise ProposalError(f"duplicate target_path in proposal: {relative}")
            seen_apply_targets.add(relative)
            if parts[0] == "raw-sources":
                raise ProposalError(f"RAW paths are not canonical apply targets: {relative}")
            allowed_own = any(_matches_prefix(relative, prefix) for prefix in allowed_prefixes)
            if not allowed_own:
                if (parts[0].startswith("12-") and parts[0] != "12-shared") or any(
                    _matches_prefix(relative, prefix) for prefix in other_prefixes
                ):
                    raise ProposalError(f"another agent's private path is forbidden: {relative}")
            target = _relative_file(vault_root, relative)
            current = target.read_bytes() if target.exists() else None
            append_text = change.get("append_text")
            if append_text is not None:
                if not isinstance(append_text, str) or not append_text:
                    raise ProposalError(f"invalid append_text for {relative}")
                current_text = current.decode("utf-8") if current is not None else ""
                if current_text and not current_text.endswith("\n"):
                    current_text += "\n"
                chunk = append_text if append_text.endswith("\n") else f"{append_text}\n"
                targets.append((target, current, (current_text + chunk).encode("utf-8")))
                continue
            expected = change["expected_sha256"]
            if expected is None and current is not None:
                raise ProposalError(f"new target already exists: {relative}")
            if expected is not None and (current is None or _sha(current) != expected):
                raise ProposalError(f"target changed after proposal creation: {relative}")
            targets.append((target, current, change["new_text"].encode("utf-8")))

        written_targets: list[tuple[Path, bytes | None]] = []
        try:
            for target, current, write_bytes in targets:
                _atomic_write(target, write_bytes, proposal_id)
                written_targets.append((target, current))
            record = {
                "status": "applied",
                "at": _now(),
                "approval_sha256": approval["approval_sha256"],
                "targets": [change["target_path"] for change in proposal["changes"]],
            }
            _append_lifecycle(runtime_root, proposal_id, record)
            return record
        except Exception:
            for target, current in reversed(written_targets):
                if current is None:
                    target.unlink(missing_ok=True)
                else:
                    _atomic_write(target, current, f"{proposal_id}.rollback")
            raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review and apply Obsidian Memory canonical change proposals")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ["show", "approve", "apply", "reject"]:
        command = sub.add_parser(name)
        command.add_argument("--runtime-root", required=True, type=Path)
        command.add_argument("--proposal-id", required=True)
        if name == "apply":
            command.add_argument("--vault-root", required=True, type=Path)
        if name == "approve":
            command.add_argument("--note", default="")
        if name == "reject":
            command.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    approved = os.environ.get("MEMORY_OPERATOR_APPROVED") == "1"
    try:
        if args.command == "show":
            result = _load(args.runtime_root, args.proposal_id)
            result["status"] = proposal_status(args.runtime_root, args.proposal_id)
        elif args.command == "approve":
            result = approve_proposal(
                runtime_root=args.runtime_root,
                proposal_id=args.proposal_id,
                operator_approved=approved,
                note=args.note,
            )
        elif args.command == "apply":
            result = apply_proposal(
                vault_root=args.vault_root,
                runtime_root=args.runtime_root,
                proposal_id=args.proposal_id,
                operator_approved=approved,
            )
        else:
            result = reject_proposal(
                runtime_root=args.runtime_root,
                proposal_id=args.proposal_id,
                operator_approved=approved,
                reason=args.reason,
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ProposalError as exc:
        print(f"proposal error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
