#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "memory_activity.py"
SCRIPTS_DIR = SCRIPT.parent


def load_module():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("memory_activity", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def event_input(**overrides) -> dict:
    values = {
        "occurred_at": "2026-11-12T04:00:00Z",
        "agent_id": "hermes-test",
        "device_id": "macbook",
        "session_id": "session-1",
        "task_id": "task-1",
        "kind": "decision",
        "summary": "승인된 활동만 공유한다.",
        "refs": ["raw-sources/converted/source.md#L1"],
        "visibility": "shared",
    }
    values.update(overrides)
    return values


def test_record_event_is_content_addressed_and_runtime_local() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        runtime = Path(tmp) / "runtime"
        event = activity.build_event(**event_input())
        assert event == activity.build_event(**event_input())
        assert event["schema_version"] == 1
        assert event["event_id"].startswith("evt_")
        assert set(event) == {
            "schema_version", "event_id", "occurred_at", "agent_id", "device_id",
            "session_id", "task_id", "kind", "summary", "refs", "visibility",
        }

        assert activity.record_event(event, runtime_root=runtime) == event
        assert not (runtime / "memory-activity" / "events.jsonl").exists()

        assert activity.record_event(event, runtime_root=runtime, apply=True) == event
        raw_path = runtime / "memory-activity" / "events.jsonl"
        rows = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines()]
        assert rows == [event]


def test_event_contract_rejects_invalid_values_and_tampered_ids() -> None:
    activity = load_module()
    for overrides in (
        {"kind": "transcript"},
        {"visibility": "public"},
        {"summary": ""},
        {"refs": "raw-sources/converted/source.md#L1"},
    ):
        try:
            activity.build_event(**event_input(**overrides))
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid event input must be rejected: {overrides}")

    with tempfile.TemporaryDirectory() as tmp:
        runtime = Path(tmp) / "runtime"
        event = activity.build_event(**event_input())
        tampered = dict(event, summary="changed without a new content hash")
        try:
            activity.record_event(tampered, runtime_root=runtime, apply=True)
        except ValueError as exc:
            assert "event_id" in str(exc)
        else:
            raise AssertionError("a tampered event id must not be stored")
        assert not (runtime / "memory-activity/events.jsonl").exists()


def test_secret_material_and_raw_payloads_are_rejected_before_any_write() -> None:
    activity = load_module()
    secrets = [
        "password=" + "hunter2",
        "token: " + "abcdef123456",
        "-----BEGIN " + "PRIVATE KEY-----\nsecret\n-----END " + "PRIVATE KEY-----",
        "sk-" + "abcdefghijklmnopqrstuvwxyz123456",
    ]
    for secret in secrets:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp) / "runtime"
            for field in ("summary", "refs"):
                value = secret if field == "summary" else ["raw-sources/converted/source.md#L1", secret]
                try:
                    event = activity.build_event(**event_input(**{field: value}))
                    activity.record_event(event, runtime_root=runtime, apply=True)
                except ValueError as exc:
                    assert "secret" in str(exc).lower()
                else:
                    raise AssertionError(f"secret in {field} must be rejected: {secret}")
            assert not (runtime / "memory-activity" / "events.jsonl").exists()

    try:
        activity.build_event(**event_input(), transcript="raw transcript")
    except TypeError:
        pass
    else:
        raise AssertionError("raw transcript fields must not be accepted")


def test_publish_creates_expected_hash_proposal_without_shared_write_and_rejects_duplicate() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("approved evidence\n", encoding="utf-8")
        shared = vault / "12-shared/memory_activity.jsonl"
        shared.parent.mkdir(parents=True)
        shared.write_text('{"existing":true}\n', encoding="utf-8")
        before = shared.read_bytes()
        expected_hash = __import__("hashlib").sha256(before).hexdigest()
        event = activity.record_event(
            activity.build_event(**event_input()), runtime_root=runtime, apply=True,
        )

        preview = activity.publish_event(
            vault_root=vault, runtime_root=runtime, event_id=event["event_id"],
        )
        assert preview["status"] == "dry-run"
        assert preview["changes"][0]["expected_sha256"] == expected_hash
        assert not (runtime / "proposals").exists()
        assert shared.read_bytes() == before

        published = activity.publish_event(
            vault_root=vault, runtime_root=runtime, event_id=event["event_id"], apply=True,
        )
        proposal = published["proposal"]
        assert proposal["status"] == "pending"
        assert proposal["changes"][0]["target_path"] == "12-shared/memory_activity.jsonl"
        assert proposal["changes"][0]["expected_sha256"] == expected_hash
        assert proposal["changes"][0]["old_text"].encode("utf-8") == before
        assert json.loads(proposal["changes"][0]["new_text"].splitlines()[-1]) == event
        assert shared.read_bytes() == before

        try:
            activity.publish_event(
                vault_root=vault, runtime_root=runtime, event_id=event["event_id"], apply=True,
            )
        except ValueError as exc:
            assert "duplicate" in str(exc).lower()
        else:
            raise AssertionError("duplicate publish must be rejected")
        assert len(list((runtime / "proposals").glob("*.json"))) == 1
        assert shared.read_bytes() == before


def test_publish_rejects_event_already_in_shared_log() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("duplicate evidence\n", encoding="utf-8")
        event = activity.record_event(
            activity.build_event(**event_input()), runtime_root=runtime, apply=True,
        )
        shared = vault / "12-shared/memory_activity.jsonl"
        shared.parent.mkdir(parents=True)
        shared.write_text(json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8")
        before = shared.read_bytes()
        try:
            activity.publish_event(
                vault_root=vault, runtime_root=runtime, event_id=event["event_id"], apply=True,
            )
        except ValueError as exc:
            assert "duplicate" in str(exc).lower()
        else:
            raise AssertionError("an event already in the shared log must not be appended twice")
        assert shared.read_bytes() == before
        assert not (runtime / "proposals").exists()


def test_private_event_cannot_be_published() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("private evidence\n", encoding="utf-8")
        event = activity.record_event(
            activity.build_event(**event_input(visibility="private")),
            runtime_root=runtime,
            apply=True,
        )
        try:
            activity.publish_event(
                vault_root=vault, runtime_root=runtime, event_id=event["event_id"], apply=True,
            )
        except PermissionError as exc:
            assert "private" in str(exc).lower()
        else:
            raise AssertionError("private activity must not create a shared proposal")
        assert not (vault / "12-shared/memory_activity.jsonl").exists()
        assert not (runtime / "proposals").exists()


def test_handoff_claim_is_runtime_local_and_claim_once() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        runtime = Path(tmp) / "runtime"
        event = activity.record_event(
            activity.build_event(**event_input(kind="handoff", summary="다음 작업을 인계한다.")),
            runtime_root=runtime,
            apply=True,
        )
        preview = activity.claim_handoff(
            runtime_root=runtime, event_id=event["event_id"], agent_id="hermes-other",
        )
        assert preview["status"] == "dry-run"
        lifecycle = runtime / "memory-activity/handoff-lifecycle.jsonl"
        assert not lifecycle.exists()

        claimed = activity.claim_handoff(
            runtime_root=runtime, event_id=event["event_id"], agent_id="hermes-other", apply=True,
        )
        assert claimed["status"] == "claimed"
        assert claimed["event_id"] == event["event_id"]
        assert claimed["agent_id"] == "hermes-other"
        assert len(lifecycle.read_text(encoding="utf-8").splitlines()) == 1
        try:
            activity.claim_handoff(
                runtime_root=runtime, event_id=event["event_id"], agent_id="hermes-third", apply=True,
            )
        except RuntimeError as exc:
            assert "already claimed" in str(exc).lower()
        else:
            raise AssertionError("a handoff must be claim-once")
        assert len(lifecycle.read_text(encoding="utf-8").splitlines()) == 1


def test_stale_shared_hash_is_rejected_on_approved_apply() -> None:
    activity = load_module()
    promotion = __import__("promotion")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("stale hash evidence\n", encoding="utf-8")
        shared = vault / "12-shared/memory_activity.jsonl"
        shared.parent.mkdir(parents=True)
        shared.write_text('{"revision":1}\n', encoding="utf-8")
        event = activity.record_event(
            activity.build_event(**event_input()), runtime_root=runtime, apply=True,
        )
        proposal = activity.publish_event(
            vault_root=vault, runtime_root=runtime, event_id=event["event_id"], apply=True,
        )["proposal"]
        promotion.approve_proposal(
            runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True,
        )
        concurrent = b'{"revision":2}\n'
        shared.write_bytes(concurrent)
        try:
            promotion.apply_proposal(
                vault_root=vault,
                runtime_root=runtime,
                proposal_id=proposal["proposal_id"],
                operator_approved=True,
            )
        except promotion.ProposalError as exc:
            assert "changed" in str(exc).lower()
        else:
            raise AssertionError("stale expected hash must block canonical apply")
        assert shared.read_bytes() == concurrent


def test_cli_supports_json_dry_run_and_approval_gated_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("CLI evidence\n", encoding="utf-8")
        base = [
            sys.executable, str(SCRIPT), "--vault", str(vault), "--runtime", str(runtime),
        ]
        record_args = [
            "record", "--occurred-at", "2026-11-12T04:00:00Z", "--agent-id", "hermes-test",
            "--device-id", "macbook", "--session-id", "session-1", "--task-id", "task-1",
            "--kind", "handoff", "--summary", "CLI handoff", "--ref", "raw-sources/converted/source.md#L1",
            "--visibility", "shared", "--json",
        ]

        def cli(extra: list[str], *, approved: bool = False) -> subprocess.CompletedProcess[str]:
            env = os.environ.copy()
            env.pop("MEMORY_OPERATOR_APPROVED", None)
            if approved:
                env["MEMORY_OPERATOR_APPROVED"] = "1"
            return subprocess.run(base + extra, env=env, check=False, text=True, capture_output=True)

        dry = cli(record_args)
        assert dry.returncode == 0, dry.stderr
        event = json.loads(dry.stdout)["event"]
        raw = runtime / "memory-activity/events.jsonl"
        assert not raw.exists()

        denied = cli(record_args + ["--apply"])
        assert denied.returncode != 0
        assert not raw.exists()
        recorded = cli(record_args + ["--apply"], approved=True)
        assert recorded.returncode == 0, recorded.stderr
        assert raw.is_file()

        listed = cli(["list", "--json"])
        assert listed.returncode == 0, listed.stderr
        assert [row["event_id"] for row in json.loads(listed.stdout)["events"]] == [event["event_id"]]

        publish_args = ["publish", "--event-id", event["event_id"], "--json"]
        publish_dry = cli(publish_args)
        assert publish_dry.returncode == 0, publish_dry.stderr
        assert not (runtime / "proposals").exists()
        assert cli(publish_args + ["--apply"]).returncode != 0
        published = cli(publish_args + ["--apply"], approved=True)
        assert published.returncode == 0, published.stderr
        assert json.loads(published.stdout)["proposal"]["status"] == "pending"
        assert not (vault / "12-shared/memory_activity.jsonl").exists()

        claim_args = ["claim", "--event-id", event["event_id"], "--agent-id", "hermes-other", "--json"]
        claim_dry = cli(claim_args)
        assert claim_dry.returncode == 0, claim_dry.stderr
        assert not (runtime / "memory-activity/handoff-lifecycle.jsonl").exists()
        assert cli(claim_args + ["--apply"]).returncode != 0
        claimed = cli(claim_args + ["--apply"], approved=True)
        assert claimed.returncode == 0, claimed.stderr
        assert json.loads(claimed.stdout)["status"] == "claimed"


def test_record_is_idempotent_and_default_runtime_uses_outside_vault_override() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        vault.mkdir()
        runtime = root / "runtime"
        event = activity.build_event(**event_input())
        activity.record_event(event, runtime_root=runtime, apply=True)
        activity.record_event(event, runtime_root=runtime, apply=True)
        raw = runtime / "memory-activity/events.jsonl"
        assert len(raw.read_text(encoding="utf-8").splitlines()) == 1
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("evidence\n", encoding="utf-8")
        env = dict(os.environ, MEMORY_OPERATOR_APPROVED="1", OBSIDIAN_MEMORY_RUNTIME_ROOT=str(runtime))
        result = subprocess.run([
            sys.executable, str(SCRIPT), "--vault", str(vault), "record",
            "--occurred-at", "2026-11-12T04:00:00Z", "--agent-id", "hermes-test",
            "--device-id", "macbook", "--session-id", "session-1", "--task-id", "task-1",
            "--kind", "decision", "--summary", "outside vault", "--visibility", "private", "--apply", "--json",
        ], env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        assert not (vault / ".memory-runtime").exists()
        assert raw.is_file()


def test_concurrent_record_is_serialized_and_handoff_claims_once() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        runtime = Path(tmp) / "runtime"
        event = activity.build_event(**event_input())
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: activity.record_event(event, runtime_root=runtime, apply=True), range(12)))
        raw = runtime / "memory-activity/events.jsonl"
        assert len(raw.read_text(encoding="utf-8").splitlines()) == 1
        handoff = activity.build_event(**event_input(kind="handoff", task_id="task-handoff"))
        activity.record_event(handoff, runtime_root=runtime, apply=True)
        def claim(index):
            try:
                return activity.claim_handoff(runtime_root=runtime, event_id=handoff["event_id"], agent_id=f"agent-{index}", apply=True)
            except RuntimeError as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(claim, range(6)))
        assert sum(isinstance(result, dict) and result.get("status") == "claimed" for result in results) == 1
        assert all(isinstance(result, dict) or "already claimed" in result for result in results), results


def test_evidence_symlink_escape_and_publish_snapshot_race_are_rejected() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        outside = root / "outside.md"
        outside.write_text("outside private evidence\n", encoding="utf-8")
        link = vault / "raw-sources/converted/source.md"
        link.parent.mkdir(parents=True)
        link.symlink_to(outside)
        event = activity.build_event(**event_input())
        activity.record_event(event, runtime_root=runtime, apply=True)
        try:
            activity.publish_event(vault_root=vault, runtime_root=runtime, event_id=event["event_id"])
        except ValueError:
            pass
        else:
            raise AssertionError("evidence symlink escape must be rejected before preview")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("evidence\n", encoding="utf-8")
        outside = root / "outside.jsonl"
        outside.write_text('{"event_id":"evt_outside","visibility":"private"}\n', encoding="utf-8")
        shared = vault / "12-shared"
        shared.mkdir()
        (shared / "memory_activity.jsonl").symlink_to(outside)
        event = activity.build_event(**event_input())
        activity.record_event(event, runtime_root=runtime, apply=True)
        try:
            activity.publish_event(vault_root=vault, runtime_root=runtime, event_id=event["event_id"])
        except ValueError:
            pass
        else:
            raise AssertionError("shared activity symlink must be rejected before dry-run reads")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("evidence\n", encoding="utf-8")
        target = vault / "12-shared/memory_activity.jsonl"
        target.parent.mkdir(parents=True)
        target.write_text("", encoding="utf-8")
        event = activity.build_event(**event_input())
        activity.record_event(event, runtime_root=runtime, apply=True)
        original_create = activity.create_proposal
        def mutate_before_create(**kwargs):
            target.write_text('{"event_id":"evt_intervening"}\n', encoding="utf-8")
            return original_create(**kwargs)
        try:
            with patch.object(activity, "create_proposal", side_effect=mutate_before_create):
                activity.publish_event(vault_root=vault, runtime_root=runtime, event_id=event["event_id"], apply=True)
        except Exception as exc:
            assert "changed" in str(exc)
        else:
            raise AssertionError("stale publication snapshot must not bind to a new target hash")
        assert "evt_intervening" in target.read_text(encoding="utf-8")


def test_cross_device_handoff_claim_uses_shared_lease_and_blocks_second_device() -> None:
    activity = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        (vault / "12-shared").mkdir(parents=True)
        runtime_a = Path(tmp) / "runtime-a"
        runtime_b = Path(tmp) / "runtime-b"
        event = activity.build_event(**event_input(kind="handoff", summary="다른 기기로 인계한다."))
        # the handoff reached device B only through the synced shared log
        (vault / "12-shared/memory_activity.jsonl").write_text(json.dumps(event, sort_keys=True) + "\n", encoding="utf-8")
        claimed = activity.claim_handoff(
            runtime_root=runtime_b, event_id=event["event_id"], agent_id="claude-b", apply=True,
            vault_root=vault, device_id="laptop",
        )
        assert claimed["distributed_lock"] == f"handoff:{event['event_id']}"
        assert claimed["confirmed"] is False
        try:
            activity.claim_handoff(
                runtime_root=runtime_a, event_id=event["event_id"], agent_id="claude-a", apply=True,
                vault_root=vault, device_id="macbook",
            )
        except RuntimeError as exc:
            assert "another device" in str(exc)
        else:
            raise AssertionError("second device must not claim a held handoff")
        done = activity.complete_handoff(
            vault_root=vault, event_id=event["event_id"], agent_id="claude-b", device_id="laptop", apply=True,
        )
        assert done["status"] == "completed"


if __name__ == "__main__":
    test_record_event_is_content_addressed_and_runtime_local()
    test_event_contract_rejects_invalid_values_and_tampered_ids()
    test_secret_material_and_raw_payloads_are_rejected_before_any_write()
    test_publish_creates_expected_hash_proposal_without_shared_write_and_rejects_duplicate()
    test_publish_rejects_event_already_in_shared_log()
    test_private_event_cannot_be_published()
    test_handoff_claim_is_runtime_local_and_claim_once()
    test_stale_shared_hash_is_rejected_on_approved_apply()
    test_cli_supports_json_dry_run_and_approval_gated_apply()
    test_record_is_idempotent_and_default_runtime_uses_outside_vault_override()
    test_concurrent_record_is_serialized_and_handoff_claims_once()
    test_evidence_symlink_escape_and_publish_snapshot_race_are_rejected()
    test_cross_device_handoff_claim_uses_shared_lease_and_blocks_second_device()
    print("memory_activity tests passed")
