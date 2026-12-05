"""The standard-library multipart reader and the document storage (#41), without a database."""

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx2
import pytest

from app.documents.storage import DocumentStorage, StorageUnavailable, content_hash
from app.documents.upload import (
    BodyTooLarge,
    MalformedForm,
    boundary_of,
    parse_form,
    read_body,
)


def encoded(fields: dict[str, str], file: tuple[str, bytes, str] | None) -> tuple[bytes, str]:
    """A body and its Content-Type, as an HTTP client encodes them."""
    files = {"file": file} if file is not None else {"x": (None, b"")}
    request = httpx2.Request("POST", "https://testserver/", data=fields, files=files)
    return request.read(), request.headers["content-type"]


@pytest.mark.parametrize("size", [1, 2, 1000, 65_537])
def test_file_bytes_are_kept_exactly(size: int) -> None:
    content = os.urandom(size)
    body, content_type = encoded({"kind": "terms"}, ("a.pdf", content, "application/pdf"))

    form = parse_form(body, boundary_of(content_type))

    assert form.fields == {"kind": "terms"}
    assert form.files["file"].content == content
    assert form.files["file"].media_type == "application/pdf"
    assert form.files["file"].file_name == "a.pdf"


def test_line_breaks_at_the_edges_of_a_file_are_kept() -> None:
    for content in (b"\r\n", b"\r", b"\n", b"\r\n\r\n", b"--\r\n", b"x\r\n--"):
        body, content_type = encoded({}, ("a.txt", content, "text/plain"))
        assert parse_form(body, boundary_of(content_type)).files["file"].content == content


def test_a_file_without_a_media_type_is_octet_stream_and_a_path_is_dropped() -> None:
    boundary = "b0undary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="C:\\docs\\terms.txt"\r\n'
        "\r\n"
        "[Placeholder]\r\n"
        f"--{boundary}--\r\n"
    ).encode()

    upload = parse_form(body, boundary).files["file"]

    assert upload.file_name == "terms.txt"
    assert upload.media_type == "application/octet-stream"


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json",
        "multipart/form-data",
        "multipart/form-data; boundary=",
        "multipart/form-data; boundary=" + "x" * 71,
    ],
)
def test_a_body_that_is_not_multipart_form_data_is_refused(content_type: str) -> None:
    with pytest.raises(MalformedForm):
        boundary_of(content_type)


@pytest.mark.parametrize(
    "body",
    [
        b"no boundary at all",
        b'--b\r\nContent-Disposition: form-data; name="kind"\r\n\r\nterms\r\n',  # not closed
        b"--b\r\nContent-Disposition: form-data\r\n\r\nterms\r\n--b--\r\n",  # no name
        b'--b\r\nContent-Disposition: attachment; name="a"\r\n\r\nx\r\n--b--\r\n',
        b'--b\r\nContent-Disposition: form-data; name="a"\r\nno end of headers--b--',
        b"--bjunk\r\n\r\nx\r\n--b--\r\n",
    ],
)
def test_a_malformed_body_is_refused(body: bytes) -> None:
    with pytest.raises(MalformedForm):
        parse_form(body, "b")


def test_reading_stops_above_the_limit() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(10):
            yield b"x" * 100

    assert asyncio.run(read_body(chunks(), 1000)) == b"x" * 1000
    with pytest.raises(BodyTooLarge):
        asyncio.run(read_body(chunks(), 999))


def test_storage_round_trip_and_hash_check(tmp_path: Path) -> None:
    storage = DocumentStorage(str(tmp_path / "nested" / "documents"))
    key = "a" * 32
    storage.create(key, b"[Placeholder]")

    assert storage.read(key, content_hash(b"[Placeholder]")) == b"[Placeholder]"
    with pytest.raises(StorageUnavailable):
        storage.read(key, content_hash(b"something else"))


@pytest.mark.parametrize("key", ["../etc/passwd", "A" * 32, "a" * 31, ""])
def test_storage_refuses_a_key_it_did_not_generate(tmp_path: Path, key: str) -> None:
    with pytest.raises(StorageUnavailable):
        DocumentStorage(str(tmp_path)).create(key, b"x")


def test_unconfigured_storage_refuses_everything() -> None:
    storage = DocumentStorage(None)

    assert not storage.configured
    with pytest.raises(StorageUnavailable):
        storage.create("a" * 32, b"x")
    with pytest.raises(StorageUnavailable):
        storage.read("a" * 32, content_hash(b"x"))
