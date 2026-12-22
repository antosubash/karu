"""Round-5 DX regressions: public UploadFile export, upload field type, broader MIME sniffing."""

from __future__ import annotations

import io
import zipfile

import pytest
from pydantic import BaseModel
from starlette.datastructures import UploadFile as StarletteUploadFile

from karu.validation import (
    FileRule,
    UploadedFile,
    UploadFile,
    ValidationError,
    field,
    sniff_mime,
    validate,
)


def _zip(names: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in names:
            zf.writestr(name, "<x/>")
    return buf.getvalue()


def _odf() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text")
        zf.writestr("content.xml", "<x/>")
    return buf.getvalue()


def test_upload_file_is_the_starlette_class() -> None:
    assert UploadFile is StarletteUploadFile


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00", "video/mp4"),
        (b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00", "video/quicktime"),
        (b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00", "image/avif"),
        (b"\x1aE\xdf\xa3\x93B\x82\x88matroska", "video/x-matroska"),
        (b"\x1aE\xdf\xa3\x9fB\x86\x81\x01B\xf7\x81\x01B\x82\x84webm", "video/webm"),
        (b"ID3\x04\x00\x00\x00\x00", "audio/mpeg"),
        (b"RIFF\x24\x00\x00\x00WAVEfmt ", "audio/wav"),
        (b"\x1f\x8b\x08\x00", "application/gzip"),
        (b"%PDF-1.7\n", "application/pdf"),
    ],
)
def test_sniff_mime_magic_types(data: bytes, expected: str) -> None:
    assert sniff_mime(data) == expected


def test_sniff_mime_office_and_zip_containers() -> None:
    assert sniff_mime(_zip(["[Content_Types].xml", "word/document.xml"])) == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert sniff_mime(_zip(["[Content_Types].xml", "xl/workbook.xml"])) == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert sniff_mime(_zip(["[Content_Types].xml", "ppt/presentation.xml"])) == (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    )
    assert sniff_mime(_odf()) == "application/vnd.oasis.opendocument.text"
    assert sniff_mime(_zip(["a.txt"])) == "application/zip"


def test_sniff_mime_text_is_opt_in_and_refined_by_extension() -> None:
    assert sniff_mime(b"just some text") is None  # magic-only by default
    assert sniff_mime(b"hello\nworld\n", text=True) == "text/plain"
    assert sniff_mime(b"a,b\n1,2\n", filename="x.csv", text=True) == "text/csv"
    assert sniff_mime(b"# T\n", filename="r.md", text=True) == "text/markdown"
    assert sniff_mime("héllo".encode(), text=True) == "text/plain"
    assert sniff_mime(b"bin\x00ary", text=True) is None
    assert sniff_mime(b"\x89PNG\r\n\x1a\n....", text=True) == "image/png"


class _Form(BaseModel):
    doc: UploadedFile
    extra: UploadedFile | None = None


async def test_uploaded_file_field_needs_no_arbitrary_types_config() -> None:
    up = UploadFile(file=io.BytesIO(b"a,b\n1,2\n"), filename="grades.csv")
    out = await validate(
        _Form,
        {"doc": up},
        field("doc", FileRule(max_bytes=1024, mimes=("text/csv",), extensions=("csv",))),
    )
    assert out.doc.filename == "grades.csv"
    with pytest.raises(ValidationError) as exc_info:
        await validate(_Form, {"doc": "not-a-file"})
    assert "doc" in exc_info.value.errors


async def test_file_rule_text_plain_accepts_text_and_rejects_binary() -> None:
    rule = field("doc", FileRule(mimes=("text/plain",)))
    ok = UploadFile(file=io.BytesIO(b"notes\n"), filename="notes.txt")
    out = await validate(_Form, {"doc": ok}, rule)
    assert out.doc is ok
    assert out.doc.filename == "notes.txt"
    bad = UploadFile(file=io.BytesIO(b"\x00\x01\x02binary"), filename="notes.txt")
    with pytest.raises(ValidationError):
        await validate(_Form, {"doc": bad}, rule)


async def test_file_rule_accepts_docx_by_content() -> None:
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    rule = field("doc", FileRule(mimes=(docx,)))
    data = _zip(["[Content_Types].xml", "word/document.xml"])
    up = UploadFile(file=io.BytesIO(data), filename="essay.docx")
    out = await validate(_Form, {"doc": up}, rule)
    assert out.doc is up
    assert out.doc.filename == "essay.docx"

    plain_zip = UploadFile(file=io.BytesIO(_zip(["a.txt"])), filename="fake.docx")
    with pytest.raises(ValidationError) as exc_info:
        await validate(_Form, {"doc": plain_zip}, rule)
    assert "doc" in exc_info.value.errors


async def test_file_rule_rejects_html_svg_js_and_csv_when_only_text_plain_allowed() -> None:
    rule = field("doc", FileRule(mimes=("image/png", "image/jpeg", "text/plain")))

    evil_html = UploadFile(
        file=io.BytesIO(b"<html><script>alert(1)</script></html>"),
        filename="evil.png",
    )
    assert sniff_mime(b"<html><script>alert(1)</script></html>") == "text/html"
    with pytest.raises(ValidationError):
        await validate(_Form, {"doc": evil_html}, rule)

    evil_svg = UploadFile(
        file=io.BytesIO(b"<svg onload=alert(1)></svg>"),
        filename="notes.txt",
    )
    assert sniff_mime(b"<svg onload=alert(1)></svg>") == "image/svg+xml"
    with pytest.raises(ValidationError):
        await validate(_Form, {"doc": evil_svg}, rule)

    evil_js = UploadFile(file=io.BytesIO(b"alert(1)\n"), filename="payload.js")
    with pytest.raises(ValidationError):
        await validate(_Form, {"doc": evil_js}, rule)

    csv_upload = UploadFile(file=io.BytesIO(b"a,b\n1,2\n"), filename="grades.csv")
    with pytest.raises(ValidationError):
        await validate(_Form, {"doc": csv_upload}, rule)

    # Explicit opt-in for text/html and text/csv still works.
    html_rule = field("doc", FileRule(mimes=("text/html",)))
    ok_html = UploadFile(file=io.BytesIO(b"<html><body>hi</body></html>"), filename="page.html")
    out = await validate(_Form, {"doc": ok_html}, html_rule)
    assert out.doc is ok_html

    # Leading HTML/XML comments and multi-whitespace DOCTYPE must not bypass text/plain.
    for payload in (
        b"<!-- --><script>alert(1)</script>",
        b"<!-- unclosed comment",
        b"<!-- --><svg onload=alert(1)>",
        b"<!doctype  html><script>alert(1)</script>",
        b"<!doctype\thtml><body>hi</body>",
    ):
        disguised = UploadFile(file=io.BytesIO(payload), filename="notes.txt")
        with pytest.raises(ValidationError):
            await validate(_Form, {"doc": disguised}, rule)

    # XML-wrapped SVG with >512 bytes of comment padding before <svg> must still be image/svg+xml.
    padded_svg = b'<?xml version="1.0"?>' + (b"<!-- " + b"x" * 600 + b" -->") + b"<svg/>"
    assert sniff_mime(padded_svg, filename="icon.xml", text=True) == "image/svg+xml"
