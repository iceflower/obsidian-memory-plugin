#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())


def load_module(name: str):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
import datetime as dt


def draft(status: str, day: str, agent: str = "agent", extra: str = "session_id: s1\nupdated: x\n") -> str:
    return f"---\ntype: session-draft\nstatus: {status}\nagent_id: {agent}\n{extra}session_date: {day}\n---\n\nbody\n"


def test_report_counts_stale_incomplete_and_gaps() -> None:
    mod = load_module("session_registry")
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        drafts = vault / "12-agent/session-drafts"
        write(drafts / "draft-2026-11-01-a.md", draft("draft", "2026-11-01"))
        write(drafts / "draft-2026-11-01-b.md", draft("reviewed", "2026-11-01"))
        write(drafts / "draft-2026-11-10-c.md", draft("draft", "2026-11-10", extra=""))
        write(drafts / "draft-2026-11-11-d.md", draft("odd", "2026-11-11", agent="someone"))
        write(vault / "12-agent/memory_active.md", "## Recently Done\n- 2026-11-10: did it\n")
        write(vault / "12-agent/memory_done_archive.md", "- 2026-11-11: archived\n")
        before = sorted(p.as_posix() for p in vault.rglob("*"))
        report = mod.session_report(vault, "agent", stale_days=7, today=dt.date(2026, 11, 13))
        assert report["counts"] == {"draft": 2, "reviewed": 1, "other": 1}
        assert report["by_day"]["2026-11-01"] == {"draft": 1, "reviewed": 1}
        assert [s["draft"] for s in report["stale"]] == ["12-agent/session-drafts/draft-2026-11-01-a.md"]
        assert report["incomplete"][0]["draft"].endswith("draft-2026-11-10-c.md")
        assert report["continuity_gaps"] == ["2026-11-01"]
        assert report["other_agent"] == ["12-agent/session-drafts/draft-2026-11-11-d.md"]
        assert report["blockers"] == [] and len(report["warnings"]) == 4
        assert sorted(p.as_posix() for p in vault.rglob("*")) == before


def test_missing_agent_is_blocker_and_cli_exit() -> None:
    mod = load_module("session_registry")
    with tempfile.TemporaryDirectory() as tmp:
        assert mod.session_report(Path(tmp), "")["blockers"]
        assert mod.session_report(Path(tmp), "../x")["blockers"]
        out = StringIO()
        with redirect_stdout(out):
            code = mod.main(["--vault", tmp, "--agent", "agent", "--json"])
        assert code == 0
        assert json.loads(out.getvalue())["total"] == 0


if __name__ == "__main__":
    test_report_counts_stale_incomplete_and_gaps()
    test_missing_agent_is_blocker_and_cli_exit()
    print("session_registry tests passed")
