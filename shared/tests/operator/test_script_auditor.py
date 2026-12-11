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


def test_audit_flags_risks_and_accepts_clean_scripts() -> None:
    mod = load_module("script_auditor")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "scripts"
        write(d / "helper.py", "def f():\n    return 1\n")
        write(d / "clean.py", "from __future__ import annotations\nimport json\nimport helper\n\ndef g(x: int | None) -> str:\n    return json.dumps(x)\n")
        write(d / "broken.py", "def (:\n")
        write(d / "thirdparty.py", "import yaml\n")
        write(d / "optional.py", "try:\n    import networkx\nexcept ImportError:\n    networkx = None\n")
        write(d / "py39.py", "def g(x: int | None) -> None:\n    pass\n")
        write(d / "writer.py", "from pathlib import Path\nPath('x').write_text('y')\n")
        write(d / "gated.py", "import os\nfrom pathlib import Path\nif os.environ.get('MEMORY_OPERATOR_APPROVED') == '1':\n    Path('x').write_text('y')\n")
        write(d / "net.py", "from urllib import request\n")
        before = sorted(p.as_posix() for p in Path(tmp).rglob("*"))
        report = mod.audit_scripts([d])
        by = {Path(s["script"]).name: s for s in report["scripts"]}
        assert by["clean.py"]["blockers"] == [] and by["clean.py"]["warnings"] == []
        assert by["broken.py"]["blockers"]
        assert by["thirdparty.py"]["blockers"]
        assert not by["optional.py"]["blockers"] and by["optional.py"]["info"]
        assert any("PEP 604" in w for w in by["py39.py"]["warnings"])
        assert any("approval gate" in w for w in by["writer.py"]["warnings"])
        assert by["gated.py"]["warnings"] == []
        assert any("network" in w for w in by["net.py"]["warnings"])
        assert len(report["blockers"]) == 2
        assert sorted(p.as_posix() for p in Path(tmp).rglob("*")) == before


def test_asset_drift_is_reported() -> None:
    mod = load_module("script_auditor")
    with tempfile.TemporaryDirectory() as tmp:
        installed = Path(tmp) / "vault/12-shared/scripts"
        assets = Path(tmp) / "assets"
        write(installed / "same.py", "x = 1\n")
        write(installed / "changed.py", "x = 1\n")
        write(installed / "extra.py", "x = 1\n")
        write(assets / "scripts/same.py", "x = 1\n")
        write(assets / "scripts/changed.py", "x = 2\n")
        write(assets / "scripts/new.py", "x = 1\n")
        report = mod.audit_scripts([installed], assets)
        states = {d["script"]: d["state"] for d in report["drift"]}
        assert states == {"changed.py": "differs", "extra.py": "extra_installed", "new.py": "missing_installed"}


def test_repo_scripts_audit_clean() -> None:
    mod = load_module("script_auditor")
    report = mod.audit_scripts([ROOT])
    assert report["blockers"] == [], report["blockers"]


def test_docstring_gate_token_does_not_bypass_write_warning() -> None:
    mod = load_module("script_auditor")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "scripts"
        write(
            d / "spoof.py",
            '"""Fake docstring mentioning MEMORY_OPERATOR_APPROVED and --apply."""\n'
            "from pathlib import Path\n"
            "Path('x').write_text('y')\n",
        )
        report = mod.audit_scripts([d])
        by = {Path(s["script"]).name: s for s in report["scripts"]}
        assert any("approval gate" in w for w in by["spoof.py"]["warnings"]), by


def test_os_open_write_flagged_and_readonly_ignored() -> None:
    mod = load_module("script_auditor")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "scripts"
        write(d / "os_write.py", "import os\nos.open('x', os.O_WRONLY | os.O_CREAT, 0o600)\n")
        write(d / "os_read.py", "import os\nos.open('x', os.O_RDONLY)\n")
        report = mod.audit_scripts([d])
        by = {Path(s["script"]).name: s for s in report["scripts"]}
        assert any("os.open()" in w for w in by["os_write.py"]["warnings"]), by["os_write.py"]
        assert by["os_read.py"]["warnings"] == [], by["os_read.py"]


if __name__ == "__main__":
    test_audit_flags_risks_and_accepts_clean_scripts()
    test_asset_drift_is_reported()
    test_repo_scripts_audit_clean()
    test_docstring_gate_token_does_not_bypass_write_warning()
    test_os_open_write_flagged_and_readonly_ignored()
    print("script_auditor tests passed")
