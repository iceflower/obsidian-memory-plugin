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
    "__future__", "abc", "argparse", "ast", "base64", "bisect", "bz2", "codecs", "collections", "contextlib", "copy", "csv", "dataclasses",
    "datetime", "difflib", "email", "enum", "errno", "fcntl", "fnmatch", "functools", "glob", "gzip", "hashlib", "heapq", "html", "http",
    "importlib", "io", "itertools", "json", "logging", "lzma", "math", "mimetypes", "operator", "os", "pathlib", "platform",
    "pprint", "random", "re", "shlex", "shutil", "signal", "socket", "sqlite3", "statistics", "string", "struct",
    "subprocess", "sys", "tempfile", "textwrap", "threading", "time", "traceback", "types", "typing", "unicodedata",
    "unittest", "urllib", "uuid", "warnings", "xml", "zipfile", "zlib",
}
STDLIB = set(getattr(sys, "stdlib_module_names", ())) or FALLBACK_STDLIB
NETWORK = {"urllib.request", "http.client", "socket", "requests", "urllib3", "httpx", "aiohttp", "ftplib", "smtplib"}
GATE_TOKENS = ("MEMORY_OPERATOR_APPROVED", "--apply", "runtime_root")
DERIVED_TOKENS = ("graphify-out", "GRAPHIFY_OUT")
WRITE_ATTRS = {"write_text", "write_bytes", "unlink", "rmdir", "rename", "replace", "touch", "symlink_to"}
WRITE_FUNCS = {("os", "open"), ("os", "replace"), ("os", "remove"), ("os", "rename"), ("os", "unlink"), ("shutil", "move"),
               ("shutil", "rmtree"), ("shutil", "copy"), ("shutil", "copy2"), ("shutil", "copyfile"), ("shutil", "copytree")}
OPEN_MODULE_FUNCS = {("io", "open"), ("codecs", "open"), ("gzip", "open"), ("bz2", "open"), ("lzma", "open"), ("os", "fdopen")}
SKIP_PARTS = {"__pycache__", "tests", "graphify-out"}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _handler_catches_import(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    names: list[str] = []
    if isinstance(handler.type, ast.Name):
        names.append(handler.type.id)
    elif isinstance(handler.type, ast.Tuple):
        for elt in handler.type.elts:
            if isinstance(elt, ast.Name):
                names.append(elt.id)
    return any(name in {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"} for name in names)


def _guarded_nodes(tree: ast.AST) -> set[int]:
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(_handler_catches_import(h) for h in node.handlers):
            for child in node.body:
                for inner in ast.walk(child):
                    guarded.add(id(inner))
    return guarded


def _has_future_annotations(tree: ast.AST) -> bool:
    body = getattr(tree, "body", ())
    return any(
        isinstance(stmt, ast.ImportFrom)
        and stmt.module == "__future__"
        and any(alias.name == "annotations" for alias in stmt.names)
        for stmt in body
    )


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


def _runtime_bitor_type(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"isinstance", "issubclass"}:
            if len(node.args) >= 2:
                for inner in ast.walk(node.args[1]):
                    if isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.BitOr):
                        return True
    return False


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                ids.add(id(body[0].value))
    return ids


def _code_tokens(tree: ast.AST) -> list[str]:
    doc_ids = _docstring_node_ids(tree)
    tokens: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            tokens.append(node.value)
        elif isinstance(node, ast.Name):
            tokens.append(node.id)
        elif isinstance(node, ast.Attribute):
            tokens.append(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            tokens.append(node.arg)
    return tokens


def _imported_func_aliases(tree: ast.AST) -> dict[str, tuple[str, str]]:
    aliases: dict[str, tuple[str, str]] = {}
    tracked = WRITE_FUNCS | OPEN_MODULE_FUNCS
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            mod = node.module.split(".", 1)[0]
            for alias in node.names:
                pair = (mod, alias.name)
                if pair in tracked:
                    aliases[alias.asname or alias.name] = pair
    return aliases


def _is_write_mode(mode_node: ast.AST | None) -> bool:
    return isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str) and bool(set(mode_node.value) & {"w", "a", "x", "+"})


def _os_open_is_write(flags_node: ast.AST | None) -> bool:
    if flags_node is None:
        return True
    for inner in ast.walk(flags_node):
        if isinstance(inner, ast.Attribute) and inner.attr in {"O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND"}:
            return True
    return False


def _writes(tree: ast.AST) -> list[str]:
    aliases = _imported_func_aliases(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "open":
            mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
            if _is_write_mode(mode):
                found.append(f"open(..., {mode.value!r}) line {node.lineno}")
        elif isinstance(func, ast.Name) and func.id in aliases:
            mod, orig = aliases[func.id]
            if (mod, orig) in OPEN_MODULE_FUNCS:
                mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
                if _is_write_mode(mode):
                    found.append(f"{mod}.{orig}(..., {mode.value!r}) line {node.lineno}")
            elif (mod, orig) == ("os", "open"):
                flags = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "flags"), None)
                if _os_open_is_write(flags):
                    found.append(f"os.open() line {node.lineno}")
            else:
                found.append(f"{mod}.{orig}() line {node.lineno}")
        elif isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name) and (func.value.id, func.attr) in OPEN_MODULE_FUNCS:
                mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
                if _is_write_mode(mode):
                    found.append(f"{func.value.id}.{func.attr}(..., {mode.value!r}) line {node.lineno}")
            elif isinstance(func.value, ast.Name) and (func.value.id, func.attr) in WRITE_FUNCS:
                if (func.value.id, func.attr) == ("os", "open"):
                    flags = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "flags"), None)
                    if not _os_open_is_write(flags):
                        continue
                found.append(f"{func.value.id}.{func.attr}() line {node.lineno}")
            elif func.attr == "open":
                mode = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "mode"), None)
                if _is_write_mode(mode):
                    found.append(f".open({mode.value!r}) line {node.lineno}")
            elif func.attr == "replace":
                if (len(node.args) == 1 and not node.keywords) or any(k.arg == "target" for k in node.keywords):
                    found.append(f".replace() line {node.lineno}")
            elif func.attr in WRITE_ATTRS:
                found.append(f".{func.attr}() line {node.lineno}")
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
    has_future = _has_future_annotations(tree)
    if not has_future and _pep604(tree):
        result["warnings"].append("PEP 604 `X | None` annotations without `from __future__ import annotations` (fails on Python 3.9)")
    if _runtime_bitor_type(tree):
        result["warnings"].append("PEP 604 union `A | B` in isinstance/issubclass fails at runtime on Python 3.9")
    writes = _writes(tree)
    if writes:
        code_tokens = _code_tokens(tree)
        if any(token in tok for tok in code_tokens for token in GATE_TOKENS):
            result["info"].append(f"writes gated by approval/proposal tokens ({len(writes)} call(s))")
        elif any(token in tok for tok in code_tokens for token in DERIVED_TOKENS):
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
