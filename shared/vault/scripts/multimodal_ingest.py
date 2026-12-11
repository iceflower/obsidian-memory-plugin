#!/usr/bin/env python3
"""Approval-gated multimodal sources to RAW and converted Markdown."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Sequence
from xml.etree import ElementTree as ET

import raw_intake


RAW_INBOX = Path("raw-sources/00 RAW INBOX")
SOURCE_TYPES = {
    ".md": "note",
    ".txt": "note",
    ".docx": "docx",
    ".odt": "odt",
    ".pdf": "pdf",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".tif": "image",
    ".tiff": "image",
    ".bmp": "image",
    ".webp": "image",
    ".mp3": "audio",
    ".wav": "audio",
    ".m4a": "audio",
    ".flac": "audio",
    ".ogg": "audio",
    ".aac": "audio",
}


class IngestError(RuntimeError):
    """Base error for a refused multimodal ingest."""


class SourceSecurityError(IngestError):
    """A source violates an allow/block boundary."""


class ApprovalError(IngestError):
    """Canonical writes were requested without operator approval."""


class ConflictError(IngestError):
    """A source conflicts with an existing name or unsafe destination."""


class ConversionError(IngestError):
    """A source cannot be converted successfully."""


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _destination(vault: Path, relative: str) -> Path:
    pure = Path(relative)
    if pure.is_absolute() or ".." in pure.parts:
        raise SourceSecurityError(f"unsafe destination path: {relative}")
    cursor = vault
    for part in pure.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise SourceSecurityError(f"destination contains a symlink: {relative}")
    resolved = (vault / pure).resolve()
    if not _within(resolved, vault.resolve()):
        raise SourceSecurityError(f"destination escapes vault: {relative}")
    return vault / pure


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _convert_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs = []
    for paragraph in root.iter(namespace + "p"):
        parts = []
        for node in paragraph.iter():
            if node.tag == namespace + "t":
                parts.append(node.text or "")
            elif node.tag == namespace + "tab":
                parts.append("\t")
            elif node.tag in {namespace + "br", namespace + "cr"}:
                parts.append("\n")
        text = "".join(parts).strip()
        if text:
            paragraphs.append(text)
    return "\n\n".join(paragraphs)


def _run_external(command: list[str], label: str) -> str:
    try:
        completed = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise ConversionError(f"{label} timed out after 60s") from exc
    except OSError as exc:
        raise ConversionError(f"{label} could not be executed: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise ConversionError(
            f"{label} failed with exit code {completed.returncode}: {detail}"
        )
    return completed.stdout


def _convert_source(
    path: Path,
    *,
    pdftotext: str | None = None,
    tesseract: str | None = None,
    audio_converter: str | Sequence[str] | None = None,
) -> tuple[str, str]:
    if path.suffix.lower() == ".pdf":
        command = [pdftotext or "pdftotext", "-layout", str(path), "-"]
        return _run_external(command, "pdftotext"), "pdftotext"
    if SOURCE_TYPES.get(path.suffix.lower()) == "image":
        command = [tesseract or "tesseract", str(path), "stdout"]
        return _run_external(command, "tesseract"), "tesseract"
    if SOURCE_TYPES.get(path.suffix.lower()) == "audio":
        if not audio_converter:
            raise ConversionError("audio requires an explicitly configured --audio-converter")
        command = shlex.split(audio_converter) if isinstance(audio_converter, str) else list(audio_converter)
        if not command:
            raise ConversionError("audio requires an explicitly configured --audio-converter")
        return _run_external(command + [str(path)], "external-audio"), "external-audio"
    if path.suffix.lower() == ".docx":
        return _convert_docx(path), "docx-xml"
    if path.suffix.lower() == ".odt":
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read("content.xml"))
        namespace = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
        block_tags = {namespace + "h", namespace + "p"}
        paragraphs = []

        def _walk_odt(node: ET.Element) -> None:
            if node.tag in block_tags:
                text = "".join(node.itertext()).strip()
                if text:
                    paragraphs.append(text)
                return
            for child in node:
                _walk_odt(child)

        _walk_odt(root)
        return "\n\n".join(paragraphs), "odt-xml"
    return path.read_text(encoding="utf-8"), "text"


def _yaml(value: object) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _converted_markdown(row: dict, body: str) -> str:
    fields = {
        "title": Path(row["source_filename"]).stem,
        "type": "converted",
        "source_type": row["source_type"],
        "source_sha256": row["sha256"],
        "source_size_bytes": row["size_bytes"],
        "source_local_cache": row["local_cache_path"],
        "source_collected_at": row["source_collected_at"],
        "source_original_path": row["source_original_path"],
        "source_filename": row["source_filename"],
        "source_id": row["source_id"],
        "source_converter": row["source_converter"],
    }
    frontmatter = "\n".join(f"{key}: {_yaml(value)}" for key, value in fields.items())
    return f"---\n{frontmatter}\n---\n\n{body.rstrip()}\n"


def ingest(
    vault: Path,
    sources: Sequence[Path],
    *,
    allow: Sequence[Path],
    block: Sequence[Path] = (),
    apply: bool = False,
    pdftotext: str | None = None,
    tesseract: str | None = None,
    audio_converter: str | Sequence[str] | None = None,
) -> dict:
    if apply and os.environ.get("MEMORY_OPERATOR_APPROVED") != "1":
        raise ApprovalError("apply requires MEMORY_OPERATOR_APPROVED=1")
    vault = Path(vault).expanduser().resolve()
    allowed = [Path(root).expanduser().resolve(strict=True) for root in allow]
    blocked = [Path(root).expanduser().resolve(strict=True) for root in block]
    if not allowed:
        raise SourceSecurityError("at least one allow root is required")
    manifest_target = _destination(vault, raw_intake.MANIFEST.as_posix())
    results = []
    manifest_rows = []
    pending_writes: list[tuple[Path | None, bytes, Path, str]] = []
    manifest_updates: list[tuple[str, str, str]] = []
    planned_names: dict[str, str] = {}
    planned_hashes: dict[str, dict[str, str]] = {}
    planned_converted: dict[str, str] = {}
    planned_known_shas: set[str] = set()
    existing_manifest = raw_intake.load_manifest(vault)
    for row in existing_manifest.values():
        if row.get("converted_path") and row.get("sha256"):
            planned_converted.setdefault(row["converted_path"], row["sha256"])
    for source in sources:
        original = Path(source).expanduser().absolute()
        resolved = original.resolve(strict=True)
        if any(_within(resolved, root) for root in blocked):
            raise SourceSecurityError(f"source is under a block root: {source}")
        if not any(_within(resolved, root) for root in allowed):
            raise SourceSecurityError(f"source is outside every allow root: {source}")
        if resolved.suffix.lower() not in SOURCE_TYPES:
            raise ConversionError(f"unsupported source extension: {resolved.suffix.lower()}")
        scanned = raw_intake.scan(vault, [resolved])[0]
        if scanned["status"] in {"conflict", "blocked_zero_byte"}:
            raise ConflictError(
                f"{scanned['status']}: {resolved.name}; refusing to ingest or overwrite RAW"
            )
        raw_path = (RAW_INBOX / f"{scanned['sha256']}-{resolved.name}").as_posix()
        if scanned["status"] == "new":
            previous = planned_names.get(resolved.name)
            if previous is not None and previous != scanned["sha256"]:
                raise ConflictError(f"conflict: {resolved.name} has different content within the same batch")
            duplicate = planned_hashes.get(scanned["sha256"])
            if duplicate is not None:
                public = {key: value for key, value in scanned.items() if key != "status"}
                public.update({
                    "status": "known",
                    "source_type": SOURCE_TYPES[resolved.suffix.lower()],
                    "source_sha256": scanned["sha256"],
                    "raw_path": duplicate["raw_path"],
                    "converted_path": duplicate["converted_path"],
                    "conversion_preview": "",
                })
                results.append(public)
                continue
            collision = planned_converted.get(scanned["converted_path"])
            if collision is not None and collision != scanned["sha256"]:
                raise ConflictError(f"converted path collision: {scanned['converted_path']}")
            raw_target = _destination(vault, raw_path)
            converted_target = _destination(vault, scanned["converted_path"])
            source_bytes = resolved.read_bytes()
            if hashlib.sha256(source_bytes).hexdigest() != scanned["sha256"]:
                raise ConflictError(f"source changed during ingest: {resolved.name}")
            with tempfile.TemporaryDirectory(prefix="obsidian-ingest-") as staging:
                staged = Path(staging) / resolved.name
                staged.write_bytes(source_bytes)
                body, converter = _convert_source(
                    staged,
                    pdftotext=pdftotext,
                    tesseract=tesseract,
                    audio_converter=audio_converter,
                )
            row = {key: value for key, value in scanned.items() if key not in {"status", "local_cache_path"}}
            row.update({
                "source_type": SOURCE_TYPES[resolved.suffix.lower()],
                "local_cache_path": raw_path,
                "source_original_path": str(original),
                "source_collected_at": _now(),
                "source_converter": converter,
            })
            converted = _converted_markdown(row, body)
            public = dict(row)
            public.update({
                "status": "new",
                "source_sha256": scanned["sha256"],
                "raw_path": raw_path,
                "conversion_preview": converted,
            })
            results.append(public)
            planned_names[resolved.name] = scanned["sha256"]
            planned_hashes[scanned["sha256"]] = {"raw_path": raw_path, "converted_path": scanned["converted_path"]}
            planned_converted[scanned["converted_path"]] = scanned["sha256"]
            if apply:
                if raw_target.exists():
                    raise ConflictError(f"RAW destination already exists: {raw_path}")
                if converted_target.exists():
                    raise ConflictError(f"converted destination already exists: {scanned['converted_path']}")
                pending_writes.append((raw_target, source_bytes, converted_target, converted))
                manifest_rows.append(row)
            continue
        existing = raw_intake.load_manifest(vault).get(scanned["source_id"], {})
        known_conv_rel = existing.get("converted_path") or scanned["converted_path"]
        known_conv_target = _destination(vault, known_conv_rel)
        if not known_conv_target.is_file() and scanned["sha256"] not in planned_known_shas:
            collision = planned_converted.get(known_conv_rel)
            if collision is not None and collision != scanned["sha256"]:
                raise ConflictError(f"converted path collision: {known_conv_rel}")
            source_bytes = resolved.read_bytes()
            if hashlib.sha256(source_bytes).hexdigest() != scanned["sha256"]:
                raise ConflictError(f"source changed during ingest: {resolved.name}")
            with tempfile.TemporaryDirectory(prefix="obsidian-ingest-") as staging:
                staged = Path(staging) / resolved.name
                staged.write_bytes(source_bytes)
                body, converter = _convert_source(
                    staged,
                    pdftotext=pdftotext,
                    tesseract=tesseract,
                    audio_converter=audio_converter,
                )
            row = dict(existing)
            row.setdefault("source_id", scanned["source_id"])
            row.setdefault("source_filename", resolved.name)
            row.setdefault("sha256", scanned["sha256"])
            row.setdefault("size_bytes", scanned["size_bytes"])
            row.setdefault("local_cache_path", existing.get("local_cache_path", raw_path))
            row.update({
                "source_type": SOURCE_TYPES[resolved.suffix.lower()],
                "source_original_path": existing.get("source_original_path") or str(original),
                "source_collected_at": _now(),
                "source_converter": converter,
                "converted_path": known_conv_rel,
            })
            converted = _converted_markdown(row, body)
            public = dict(row)
            public.update({
                "status": "known",
                "source_sha256": scanned["sha256"],
                "raw_path": row["local_cache_path"],
                "converted_path": known_conv_rel,
                "conversion_preview": converted,
            })
            results.append(public)
            planned_converted[known_conv_rel] = scanned["sha256"]
            planned_known_shas.add(scanned["sha256"])
            if apply:
                pending_writes.append((None, source_bytes, known_conv_target, converted))
                manifest_updates.append((scanned["sha256"], known_conv_rel, row.get("wiki_summary_path") or scanned["wiki_summary_path"]))
            continue
        public = {key: value for key, value in scanned.items() if key != "status"}
        public.update({
            "status": "known",
            "source_type": SOURCE_TYPES[resolved.suffix.lower()],
            "source_sha256": scanned["sha256"],
            "raw_path": existing.get("local_cache_path", raw_path),
            "converted_path": known_conv_rel,
            "conversion_preview": "",
        })
        results.append(public)
    if apply:
        created: list[Path] = []
        manifest_path = manifest_target
        manifest_before = manifest_path.read_bytes() if manifest_path.exists() else None
        try:
            for raw_target, source_bytes, converted_target, converted in pending_writes:
                if raw_target is not None:
                    raw_target.parent.mkdir(parents=True, exist_ok=True)
                    handle = raw_target.open("xb")
                    created.append(raw_target)
                    with handle:
                        handle.write(source_bytes)
                converted_target.parent.mkdir(parents=True, exist_ok=True)
                converted_handle = converted_target.open("x", encoding="utf-8")
                created.append(converted_target)
                with converted_handle:
                    converted_handle.write(converted)
            if manifest_rows:
                raw_intake.append_rows(vault, manifest_rows)
            for sha, conv_rel, sum_rel in manifest_updates:
                raw_intake.record(vault, sha, conv_rel, sum_rel, None)
        except Exception:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            if manifest_before is None:
                manifest_path.unlink(missing_ok=True)
            else:
                manifest_path.write_bytes(manifest_before)
            raise
    return {"mode": "apply" if apply else "dry-run", "results": results, "applied": len(manifest_rows) + len(manifest_updates)}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert allowed local sources into RAW plus provenance Markdown; never writes Wiki pages."
    )
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--vault", "--root", dest="vault", type=Path, default=raw_intake.vault_root())
    parser.add_argument("--allow", action="append", required=True, type=Path, help="allowed source root; repeatable")
    parser.add_argument("--block", action="append", default=[], type=Path, help="denied source root; repeatable")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write new RAW, converted Markdown and manifest rows")
    mode.add_argument("--dry-run", action="store_true", help="plan and preview only (default)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--pdftotext", help="pdftotext executable (default: PATH lookup)")
    parser.add_argument("--tesseract", help="tesseract executable (default: PATH lookup)")
    parser.add_argument("--audio-converter", help="explicit command; source path is appended, transcript must be stdout")
    args = parser.parse_args(argv)
    try:
        result = ingest(
            args.vault,
            args.sources,
            allow=args.allow,
            block=args.block,
            apply=args.apply,
            pdftotext=args.pdftotext,
            tesseract=args.tesseract,
            audio_converter=args.audio_converter,
        )
    except (IngestError, OSError, UnicodeError, zipfile.BadZipFile, ET.ParseError) as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"multimodal ingest error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"# Multimodal ingest — {result['mode']}")
        for row in result["results"]:
            print(f"\n## {row['status']}: {row['source_filename']}")
            print(f"RAW: {row['raw_path']}")
            print(f"converted: {row['converted_path']}")
            print("\n" + row["conversion_preview"])
        print(f"\napplied: {result['applied']}; no summary or Wiki pages created")
    return 0


if __name__ == "__main__":
    sys.exit(main())
