#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch


TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "multimodal_ingest.py"
SCRIPTS_DIR = SCRIPT.parent


def load_module():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("multimodal_ingest", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)


def make_executable(path: Path, body: str) -> None:
    write(path, "#!/usr/bin/env python3\n" + body)
    path.chmod(0o755)


def tree_snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def make_docx(path: Path, paragraphs: list[str]) -> None:
    body = "".join(
        "<w:p><w:r><w:t>" + text + "</w:t></w:r></w:p>" for text in paragraphs
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        archive.writestr("word/document.xml", document)


def make_odt(path: Path, paragraphs: list[str]) -> None:
    body = "".join(f"<text:p>{text}</text:p>" for text in paragraphs)
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        f"<office:body><office:text>{body}</office:text></office:body>"
        "</office:document-content>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "mimetype",
            "application/vnd.oasis.opendocument.text",
            compress_type=zipfile.ZIP_STORED,
        )
        archive.writestr("content.xml", content)
        archive.writestr(
            "META-INF/manifest.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
            '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>'
            '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
            "</manifest:manifest>",
        )


def test_markdown_dry_run_previews_conversion_without_writing() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        allowed = root / "incoming"
        source = allowed / "note.md"
        write(source, "# Heading\n\nlocal body\n")
        vault = root / "vault"
        before = tree_snapshot(root)

        result = ingest.ingest(vault, [source], allow=[allowed])

        assert result["mode"] == "dry-run"
        assert result["applied"] == 0
        assert len(result["results"]) == 1
        row = result["results"][0]
        assert row["status"] == "new"
        assert row["source_type"] == "note"
        assert row["source_sha256"]
        assert "local body" in row["conversion_preview"]
        assert row["raw_path"].startswith("raw-sources/00 RAW INBOX/")
        assert row["converted_path"] == "raw-sources/converted/note.md"
        assert tree_snapshot(root) == before


def test_real_docx_zip_xml_is_converted_with_standard_library() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/report.docx"
        make_docx(source, ["First paragraph", "두 번째 문단"])
        before = tree_snapshot(root)

        result = ingest.ingest(root / "vault", [source], allow=[source.parent])

        row = result["results"][0]
        assert row["source_type"] == "docx"
        assert row["source_converter"] == "docx-xml"
        assert "First paragraph\n\n두 번째 문단" in row["conversion_preview"]
        assert tree_snapshot(root) == before


def test_real_odt_zip_xml_is_converted_with_standard_library() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/report.odt"
        make_odt(source, ["ODT first", "ODT 둘째"])
        before = tree_snapshot(root)

        result = ingest.ingest(root / "vault", [source], allow=[source.parent])

        row = result["results"][0]
        assert row["source_type"] == "odt"
        assert row["source_converter"] == "odt-xml"
        assert "ODT first\n\nODT 둘째" in row["conversion_preview"]
        assert tree_snapshot(root) == before


def test_pdf_uses_configured_pdftotext_and_previews_stdout() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/paper.pdf"
        write(source, b"%PDF-1.4\nfake fixture")
        tool = root / "tools/fake-pdftotext"
        make_executable(
            tool,
            "import sys\n"
            "assert sys.argv[1] == '-layout'\n"
            "assert sys.argv[3] == '-'\n"
            "print('PDF text from fake converter')\n",
        )
        before = tree_snapshot(root)

        result = ingest.ingest(
            root / "vault",
            [source],
            allow=[source.parent],
            pdftotext=str(tool),
        )

        row = result["results"][0]
        assert row["source_type"] == "pdf"
        assert row["source_converter"] == "pdftotext"
        assert "PDF text from fake converter" in row["conversion_preview"]
        assert tree_snapshot(root) == before


def test_failed_external_converter_is_an_explicit_error_without_writes() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/bad.pdf"
        write(source, b"%PDF broken")
        tool = root / "tools/failing-pdftotext"
        make_executable(
            tool,
            "import sys\n"
            "print('converter exploded', file=sys.stderr)\n"
            "raise SystemExit(7)\n",
        )
        before = tree_snapshot(root)

        try:
            ingest.ingest(
                root / "vault",
                [source],
                allow=[source.parent],
                pdftotext=str(tool),
            )
        except ingest.ConversionError as exc:
            assert "pdftotext" in str(exc)
            assert "converter exploded" in str(exc)
            assert "7" in str(exc)
        else:
            raise AssertionError("a failed converter must not produce a converted preview")
        assert tree_snapshot(root) == before


def test_image_uses_optional_tesseract_and_previews_ocr_stdout() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/scan.png"
        write(source, b"\x89PNG\r\n\x1a\nfake image")
        tool = root / "tools/fake-tesseract"
        make_executable(
            tool,
            "import sys\n"
            "assert sys.argv[2] == 'stdout'\n"
            "print('OCR text from fake tesseract')\n",
        )
        before = tree_snapshot(root)

        result = ingest.ingest(
            root / "vault",
            [source],
            allow=[source.parent],
            tesseract=str(tool),
        )

        row = result["results"][0]
        assert row["source_type"] == "image"
        assert row["source_converter"] == "tesseract"
        assert "OCR text from fake tesseract" in row["conversion_preview"]
        assert tree_snapshot(root) == before


def test_audio_without_explicit_converter_is_refused_without_writes() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/voice.mp3"
        write(source, b"ID3 fake audio")
        before = tree_snapshot(root)

        try:
            ingest.ingest(root / "vault", [source], allow=[source.parent])
        except ingest.ConversionError as exc:
            assert "audio-converter" in str(exc)
        else:
            raise AssertionError("audio without an explicit converter must fail")
        assert tree_snapshot(root) == before


def test_audio_uses_only_the_explicit_external_converter_stdout() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/voice.wav"
        write(source, b"RIFF fake audio")
        tool = root / "tools/fake-audio-converter"
        make_executable(
            tool,
            "import sys\n"
            "assert sys.argv[1].endswith('voice.wav')\n"
            "print('transcript from fake audio converter')\n",
        )
        before = tree_snapshot(root)

        result = ingest.ingest(
            root / "vault",
            [source],
            allow=[source.parent],
            audio_converter=str(tool),
        )

        row = result["results"][0]
        assert row["source_type"] == "audio"
        assert row["source_converter"] == "external-audio"
        assert "transcript from fake audio converter" in row["conversion_preview"]
        assert tree_snapshot(root) == before


def test_unsupported_extension_is_an_explicit_conversion_error() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/page.html"
        write(source, "<p>not supported</p>")
        before = tree_snapshot(root)

        try:
            ingest.ingest(root / "vault", [source], allow=[source.parent])
        except ingest.ConversionError as exc:
            assert "unsupported" in str(exc)
            assert ".html" in str(exc)
        else:
            raise AssertionError("unsupported source types must be rejected explicitly")
        assert tree_snapshot(root) == before


def test_apply_without_operator_approval_is_refused_before_any_write() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/note.txt"
        write(source, "body")
        before = tree_snapshot(root)

        try:
            ingest.ingest(root / "vault", [source], allow=[source.parent], apply=True)
        except ingest.ApprovalError as exc:
            assert "MEMORY_OPERATOR_APPROVED=1" in str(exc)
        else:
            raise AssertionError("apply without MEMORY_OPERATOR_APPROVED=1 must fail")
        assert tree_snapshot(root) == before


def test_approved_apply_copies_raw_writes_provenance_and_connects_raw_intake() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/My Note.txt"
        write(source, "original body\n")
        vault = root / "vault"
        before = source.read_bytes(), source.stat().st_mtime_ns

        with patch.dict(os.environ, {"MEMORY_OPERATOR_APPROVED": "1"}):
            result = ingest.ingest(vault, [source], allow=[source.parent], apply=True)

        assert result["applied"] == 1
        row = result["results"][0]
        raw = vault / row["raw_path"]
        converted = vault / "raw-sources/converted/my-note.md"
        assert raw.read_bytes() == before[0]
        assert row["source_sha256"] in raw.name
        text = converted.read_text(encoding="utf-8")
        assert 'title: "My Note"' in text
        assert 'source_type: "note"' in text
        assert f'source_sha256: "{row["source_sha256"]}"' in text
        assert f"source_size_bytes: {len(before[0])}" in text
        assert f'source_local_cache: "{row["raw_path"]}"' in text
        assert 'source_collected_at: "' in text
        assert f'source_original_path: "{source}"' in text
        assert "original body" in text
        assert (source.read_bytes(), source.stat().st_mtime_ns) == before
        assert not (vault / "wiki").exists()

        intake = importlib.import_module("raw_intake")
        manifest = intake.load_manifest(vault)[f"sha256:{row['source_sha256']}"]
        assert manifest["source_filename"] == source.name
        assert manifest["local_cache_path"] == row["raw_path"]
        assert manifest["converted_path"] == row["converted_path"]
        assert intake.scan(vault, [raw])[0]["status"] == "known"


def test_same_hash_is_known_and_does_not_rewrite_raw_converted_or_manifest() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/note.md"
        write(source, "same bytes")
        vault = root / "vault"
        with patch.dict(os.environ, {"MEMORY_OPERATOR_APPROVED": "1"}):
            first = ingest.ingest(vault, [source], allow=[source.parent], apply=True)
            before = tree_snapshot(vault)
            second = ingest.ingest(vault, [source], allow=[source.parent], apply=True)

        assert first["applied"] == 1
        assert second["applied"] == 0
        assert second["results"][0]["status"] == "known"
        assert tree_snapshot(vault) == before


def test_known_pdf_does_not_require_or_invoke_converter_again() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/paper.pdf"
        write(source, b"%PDF fake")
        tool = root / "tools/pdftotext"
        make_executable(tool, "print('converted once')\n")
        vault = root / "vault"
        with patch.dict(os.environ, {"MEMORY_OPERATOR_APPROVED": "1"}):
            ingest.ingest(
                vault,
                [source],
                allow=[source.parent],
                apply=True,
                pdftotext=str(tool),
            )
            before = tree_snapshot(vault)
            result = ingest.ingest(
                vault,
                [source],
                allow=[source.parent],
                apply=True,
                pdftotext=str(root / "tools/does-not-exist"),
            )

        assert result["applied"] == 0
        assert result["results"][0]["status"] == "known"
        assert tree_snapshot(vault) == before


def test_same_name_different_hash_aborts_entire_apply_without_overwriting_raw() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/note.md"
        write(source, "original")
        vault = root / "vault"
        with patch.dict(os.environ, {"MEMORY_OPERATOR_APPROVED": "1"}):
            first = ingest.ingest(vault, [source], allow=[source.parent], apply=True)
            raw = vault / first["results"][0]["raw_path"]
            raw_before = raw.read_bytes(), raw.stat().st_mtime_ns
            before = tree_snapshot(vault)
            write(source, "changed")
            write(root / "incoming/fresh.txt", "must not be applied")
            try:
                ingest.ingest(
                    vault,
                    [source, root / "incoming/fresh.txt"],
                    allow=[source.parent],
                    apply=True,
                )
            except ingest.ConflictError as exc:
                assert "note.md" in str(exc)
            else:
                raise AssertionError("same name with different content must abort apply")

        assert (raw.read_bytes(), raw.stat().st_mtime_ns) == raw_before
        assert tree_snapshot(vault) == before


def test_same_batch_name_collision_is_a_conflict_before_any_write() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        first = root / "a/shared.txt"
        second = root / "b/shared.txt"
        write(first, "first content")
        write(second, "different content")
        before = tree_snapshot(root)

        try:
            ingest.ingest(root / "vault", [first, second], allow=[root])
        except ingest.ConflictError as exc:
            assert "shared.txt" in str(exc)
        else:
            raise AssertionError("same-batch name collision must be a conflict")
        assert tree_snapshot(root) == before


def test_same_batch_duplicate_hash_is_known_and_applied_once() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        first = root / "incoming/first.txt"
        second = root / "incoming/copy.md"
        write(first, "identical bytes")
        write(second, "identical bytes")
        vault = root / "vault"

        with patch.dict(os.environ, {"MEMORY_OPERATOR_APPROVED": "1"}):
            result = ingest.ingest(
                vault,
                [first, second],
                allow=[first.parent],
                apply=True,
            )

        assert [row["status"] for row in result["results"]] == ["new", "known"]
        assert result["applied"] == 1
        assert len(list((vault / "raw-sources/00 RAW INBOX").iterdir())) == 1
        manifest = vault / "raw-sources/provenance/raw-local-manifest.jsonl"
        assert len(manifest.read_text(encoding="utf-8").splitlines()) == 1


def test_existing_raw_destination_is_a_conflict_and_is_never_overwritten() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/note.txt"
        write(source, "new source")
        vault = root / "vault"
        planned = ingest.ingest(vault, [source], allow=[source.parent])
        raw = vault / planned["results"][0]["raw_path"]
        write(raw, b"pre-existing RAW bytes")
        before = raw.read_bytes(), raw.stat().st_mtime_ns
        vault_before = tree_snapshot(vault)

        with patch.dict(os.environ, {"MEMORY_OPERATOR_APPROVED": "1"}):
            try:
                ingest.ingest(vault, [source], allow=[source.parent], apply=True)
            except ingest.ConflictError as exc:
                assert "RAW" in str(exc)
            else:
                raise AssertionError("an occupied RAW destination must conflict")

        assert (raw.read_bytes(), raw.stat().st_mtime_ns) == before
        assert tree_snapshot(vault) == vault_before


def test_source_outside_every_allow_root_is_denied() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        allowed = root / "allowed"
        allowed.mkdir()
        source = root / "outside.txt"
        write(source, "outside")

        try:
            ingest.ingest(root / "vault", [source], allow=[allowed])
        except ingest.SourceSecurityError as exc:
            assert "allow" in str(exc)
        else:
            raise AssertionError("a source outside every allow root must be denied")
        assert not (root / "vault").exists()


def test_symlink_escape_is_denied_before_converter_or_file_read() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        allowed = root / "allowed"
        outside = root / "outside.pdf"
        write(outside, b"%PDF outside")
        link = allowed / "escape.pdf"
        link.parent.mkdir(parents=True)
        link.symlink_to(outside)
        tool = root / "tools/must-not-run"
        make_executable(tool, "raise AssertionError('converter must not run')\n")

        try:
            ingest.ingest(
                root / "vault",
                [link],
                allow=[allowed],
                pdftotext=str(tool),
            )
        except ingest.SourceSecurityError:
            pass
        else:
            raise AssertionError("a symlink escaping the allow root must be denied")
        assert not (root / "vault").exists()


def test_cli_dry_run_json_exposes_plan_without_writing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/cli.txt"
        write(source, "CLI body")
        vault = root / "vault"
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(source),
                "--vault",
                str(vault),
                "--allow",
                str(source.parent),
                "--dry-run",
                "--json",
            ],
            capture_output=True,
            text=True,
        )

        assert completed.returncode == 0, completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["mode"] == "dry-run"
        assert payload["results"][0]["status"] == "new"
        assert "CLI body" in payload["results"][0]["conversion_preview"]
        assert not vault.exists()


def test_block_root_denies_source_even_inside_allow_root() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        allowed = root / "incoming"
        blocked = allowed / "private"
        source = blocked / "secret.txt"
        write(source, "secret")
        before = tree_snapshot(root)

        try:
            ingest.ingest(root / "vault", [source], allow=[allowed], block=[blocked])
        except ingest.SourceSecurityError as exc:
            assert "block" in str(exc)
        else:
            raise AssertionError("a source under a block root must be denied")
        assert tree_snapshot(root) == before


def test_destination_symlinks_cannot_redirect_raw_or_converted_writes() -> None:
    ingest = load_module()
    for destination in ("raw", "converted", "manifest"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "incoming/source.txt"
            write(source, "safe body")
            vault = root / "vault"
            outside = root / f"outside-{destination}"
            outside.mkdir()
            if destination == "raw":
                target = vault / "raw-sources/00 RAW INBOX"
                target.parent.mkdir(parents=True)
            elif destination == "converted":
                target = vault / "raw-sources/converted"
                target.parent.mkdir(parents=True)
            else:
                target = vault / "raw-sources/provenance"
                target.parent.mkdir(parents=True)
            target.symlink_to(outside, target_is_directory=True)
            try:
                with patch.dict(os.environ, {"MEMORY_OPERATOR_APPROVED": "1"}):
                    ingest.ingest(vault, [source], allow=[source.parent], apply=True)
            except ingest.IngestError:
                pass
            else:
                raise AssertionError("destination symlink must be rejected")
            assert not list(outside.iterdir())


def test_converted_slug_collision_aborts_before_any_write() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        first = root / "incoming/a.txt"
        second = root / "incoming/a.md"
        write(first, "first content")
        write(second, "second content")
        vault = root / "vault"
        try:
            ingest.ingest(vault, [first, second], allow=[first.parent])
        except ingest.ConflictError as exc:
            assert "converted" in str(exc)
        else:
            raise AssertionError("converted path collision must abort the plan")
        assert not vault.exists()


def test_same_batch_duplicate_reuses_first_planned_provenance() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        first = root / "incoming/first.txt"
        second = root / "incoming/second.md"
        write(first, "same content")
        write(second, "same content")
        vault = root / "vault"
        with patch.dict(os.environ, {"MEMORY_OPERATOR_APPROVED": "1"}):
            result = ingest.ingest(vault, [first, second], allow=[first.parent], apply=True)
        assert result["applied"] == 1
        new, known = result["results"]
        assert known["status"] == "known"
        assert known["raw_path"] == new["raw_path"]
        assert known["converted_path"] == new["converted_path"]
        assert (vault / known["raw_path"]).is_file()
        assert (vault / known["converted_path"]).is_file()


def test_source_mutation_between_scan_and_snapshot_is_rejected() -> None:
    ingest = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "incoming/source.txt"
        write(source, "before")
        original_scan = ingest.raw_intake.scan
        def mutating_scan(vault, targets):
            result = original_scan(vault, targets)
            source.write_text("after", encoding="utf-8")
            return result
        with patch.object(ingest.raw_intake, "scan", side_effect=mutating_scan):
            try:
                ingest.ingest(root / "vault", [source], allow=[source.parent])
            except ingest.ConflictError as exc:
                assert "changed" in str(exc)
            else:
                raise AssertionError("source mutation must invalidate the ingest snapshot")


if __name__ == "__main__":
    tests = [
        (name, function)
        for name, function in sorted(globals().items())
        if name.startswith("test_") and callable(function)
    ]
    for name, function in tests:
        function()
        print(f"PASS {name}")
    print(f"multimodal_ingest: {len(tests)} tests passed")
