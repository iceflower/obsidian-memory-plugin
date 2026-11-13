#!/usr/bin/env python3
"""Read-only maintenance audit of the vault's Python operator and graph scripts.

Per script: compiles in memory (no .pyc written); imports are stdlib or sibling/local modules
(third-party only allowed when guarded by try/except, e.g. optional networkx); PEP 604
`X | None` annotations without `from __future__ import annotations` (Python 3.9 risk);
file writes without an approval/proposal gate token; network modules. With --assets, compares
installed copies against the plugin's asset copies (differs / missing / extra).
Never rewrites scripts.

Public function: audit_scripts(dirs, assets=None) -> dict with keys blockers, warnings,
info, scripts, drift.

Usage:
  python3 12-shared/scripts/script_auditor.py [--path DIR ...] [--assets <plugin>/assets/vault] [--json]
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from pathlib import Path

from _operator_utils import markdown_table, vault_root

FALLBACK_STDLIB = {
    "__future__", "abc", "argparse", "ast", "base64", "bisect", "collections", "contextlib", "copy", "csv", "dataclasses",
    "datetime", "difflib", "email", "enum", "errno", "fnmatch", "functools", "glob", "hashlib", "heapq", "html", "http",
    "importlib", "io", "itertools", "json", "logging", "math", "mimetypes", "operator", "os", "pathlib", "platform",
    "pprint", "random", "re", "shlex", "shutil", "signal", "socket", "sqlite3", "statistics", "string", "struct",
    "subprocess", "sys", "tempfile", "textwrap", "threading", "time", "traceback", "types", "typing", "unicodedata",
    "unittest", "urllib", "uuid", "warnings", "xml", "zipfile", "zlib",
}
STDLIB = set(getattr(sys, "stdlib_module_names", ())) or FALLBACK_STDLIB
NETWORK = {"urllib.request", "http.client", "socket", "requests", "urllib3", "httpx", "aiohttp", "ftplib", "smtplib"}
GATE_TOKENS = ("MEMORY_OPERATOR_APPROVED", "--apply", "runtime_root")
DERIVED_TOKENS = ("graphify-out", "GRAPHIFY_OUT")
WRITE_ATTRS = {"write_text", "write_bytes", "unlink", "rmdir", "rename", "touch"}
WRITE_FUNCS = {("os", "replace"), ("os", "remove"), ("os", "rename"), ("os", "unlink"), ("shutil", "move"),
               ("shutil", "rmtree"), ("shutil", "copy"), ("shutil", "copy2"), ("shutil", "copyfile")}
SKIP_PARTS = {"__pycache__", "tests", "graphify-out"}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _guarded_nodes(tree: ast.AST) -> set[int]:
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            for child in node.body:
                for inner in ast.walk(child):
                    guarded.add(id(inner))
    return guarded


def _pep604(tree: ast.AST) -> bool:
    annotations: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                if arg is not None and arg.annotation is not None:
                    annotations.append(arg.annotation)
            if node.returns is not None:
                annotations.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            annotations.append(node.annotation)
    for ann in annotations:
        for inner in ast.walk(ann):
            if isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.BitOr):
                return True
    return False


def _writes(tree: ast.AST) -> list[str]:
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "open":
            mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) & {"w", "a", "x", "+"}:
                found.append(f"open(..., {mode.value!r}) line {node.lineno}")
        elif isinstance(func, ast.Attribute):
            if func.attr == "open":
                mode = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "mode"), None)
                if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) & {"w", "a", "x", "+"}:
                    found.append(f".open({mode.value!r}) line {node.lineno}")
            elif func.attr in WRITE_ATTRS:
                found.append(f".{func.attr}() line {node.lineno}")
            elif isinstance(func.value, ast.Name) and (func.value.id, func.attr) in WRITE_FUNCS:
                found.append(f"{func.value.id}.{func.attr}() line {node.lineno}")
    return found


def audit_file(path: Path, local_modules: set[str]) -> dict:
    result = {"script": path.as_posix(), "blockers": [], "warnings": [], "info": []}
    source = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source, filename=str(path))
        compile(tree, str(path), "exec", dont_inherit=True)
    except SyntaxError as exc:
        result["blockers"].append(f"does not compile: {exc.msg} (line {exc.lineno})")
        return result
    guarded = _guarded_nodes(tree)
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
        for full in names:
            top = full.split(".", 1)[0]
            if full in NETWORK or top in {"requests", "urllib3", "httpx", "aiohttp"}:
                result["warnings"].append(f"network module imported: {full} (line {node.lineno})")
            if full != names[0] and isinstance(node, ast.ImportFrom):
                continue
            if top in STDLIB or top in local_modules:
                continue
            if id(node) in guarded:
                result["info"].append(f"optional third-party import guarded by try: {top}")
            else:
                result["blockers"].append(f"non-stdlib import without guard: {top} (line {node.lineno})")
    has_future = "from __future__ import annotations" in source
    if not has_future and _pep604(tree):
        result["warnings"].append("PEP 604 `X | None` annotations without `from __future__ import annotations` (fails on Python 3.9)")
    writes = _writes(tree)
    if writes:
        if any(token in source for token in GATE_TOKENS):
            result["info"].append(f"writes gated by approval/proposal tokens ({len(writes)} call(s))")
        elif any(token in source for token in DERIVED_TOKENS):
            result["info"].append(f"writes derived graph output only ({len(writes)} call(s))")
        else:
            result["warnings"].append(f"writes files without an approval gate token: {', '.join(writes[:3])}{' …' if len(writes) > 3 else ''}")
    result["warnings"] = sorted(set(result["warnings"]))
    result["info"] = sorted(set(result["info"]))
    return result


def audit_scripts(dirs: list[Path], assets: Path | None = None) -> dict:
    scripts: list[dict] = []
    drift: list[dict] = []
    blockers: list[str] = []
    warnings: list[str] = []
    for directory in dirs:
        directory = directory.expanduser().resolve()
        if not directory.is_dir():
            warnings.append(f"script dir missing: {directory}")
            continue
        files = sorted(p for p in directory.glob("*.py") if not SKIP_PARTS & set(p.parts))
        local = {p.stem for p in files}
        for path in files:
            item = audit_file(path, local)
            scripts.append(item)
            blockers += [f"{path.name}: {b}" for b in item["blockers"]]
            warnings += [f"{path.name}: {w}" for w in item["warnings"]]
        if assets is not None:
            asset_dir = assets.expanduser().resolve() / directory.name
            if not asset_dir.is_dir():
                warnings.append(f"asset dir missing for comparison: {asset_dir}")
                continue
            installed = {p.name: p for p in files}
            shipped = {p.name: p for p in asset_dir.glob("*.py")}
            for name in sorted(set(installed) | set(shipped)):
                if name not in installed:
                    drift.append({"dir": directory.name, "script": name, "state": "missing_installed"})
                elif name not in shipped:
                    drift.append({"dir": directory.name, "script": name, "state": "extra_installed"})
                elif _sha(installed[name]) != _sha(shipped[name]):
                    drift.append({"dir": directory.name, "script": name, "state": "differs"})
    if drift:
        warnings.append(f"{len(drift)} script(s) drift from plugin assets — `setup --apply --update-tools` to refresh")
    return {"mode": "read-only", "dirs": [str(d) for d in dirs], "assets": str(assets) if assets else "",
            "audited": len(scripts), "blockers": blockers, "warnings": warnings,
            "info": [f"{s['script']}: {i}" for s in scripts for i in s["info"]], "scripts": scripts, "drift": drift}


def render_md(report: dict) -> str:
    lines = ["# Script audit", "", f"- audited: {report['audited']} script(s)",
             f"- blockers: {len(report['blockers'])}, warnings: {len(report['warnings'])}", ""]
    if report["blockers"]:
        lines += ["## Blockers", "", *[f"- {b}" for b in report["blockers"]], ""]
    if report["warnings"]:
        lines += ["## Warnings", "", *[f"- {w}" for w in report["warnings"]], ""]
    if report["drift"]:
        lines += ["## Asset drift", "", markdown_table(["dir", "script", "state"], [[d["dir"], d["script"], d["state"]] for d in report["drift"]]), ""]
    if not report["blockers"] and not report["warnings"]:
        lines.append("No findings.")
    lines.append("Read-only audit. Scripts are never rewritten.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit memory scripts for maintenance risks")
    parser.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    parser.add_argument("--path", action="append", type=Path, help="script dir to audit (repeatable); default 12-shared/scripts + 12-shared/graph")
    parser.add_argument("--assets", type=Path, help="plugin assets/vault (or repo shared/vault) to compare against")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.vault).expanduser().resolve()
    dirs = args.path or [root / "12-shared/scripts", root / "12-shared/graph"]
    report = audit_scripts(dirs, args.assets)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    return 1 if report["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
