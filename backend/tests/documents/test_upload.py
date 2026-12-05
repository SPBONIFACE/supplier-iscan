"""The standard-library multipart reader and the content hash (#41), without a database."""

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator

import httpx2
import pytest

from app.documents.service import content_hash
from app.documents.upload import (
    MAX_PART_HEADER_BYTES,
    MAX_PARTS,
    PART_HEADERS_TOO_LARGE,
    TOO_MANY_PARTS,
    BodyTooLarge,
    FormLimitExceeded,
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


def raw_form(parts: list[bytes], boundary: str = "b") -> bytes:
    body = b"".join(b"--" + boundary.encode() + b"\r\n" + part + b"\r\n" for part in parts)
    return body + b"--" + boundary.encode() + b"--\r\n"


def named(name: str) -> bytes:
    return f'Content-Disposition: form-data; name="{name}"\r\n\r\nx'.encode()


def test_up_to_the_maximum_number_of_parts_is_read() -> None:
    form = parse_form(raw_form([named(f"f{index}") for index in range(MAX_PARTS)]), "b")

    assert len(form.names) == MAX_PARTS


def test_more_parts_than_the_maximum_are_refused_before_parsing() -> None:
    # Hundreds of thousands of tiny parts (QA, #41) are refused by counting, not by parsing.
    body = raw_form([named("f")] * 300_000)

    with pytest.raises(FormLimitExceeded, match=TOO_MANY_PARTS):
        parse_form(body, "b")
    with pytest.raises(FormLimitExceeded):
        parse_form(raw_form([named("f")] * (MAX_PARTS + 1)), "b")


def test_part_headers_up_to_the_maximum_are_read_and_larger_ones_refused() -> None:
    prefix = 'Content-Disposition: form-data; name="kind"; p='
    fitting = prefix + "v" * (MAX_PART_HEADER_BYTES - len(prefix))
    form = parse_form(raw_form([fitting.encode() + b"\r\n\r\nterms"]), "b")
    assert form.fields == {"kind": "terms"}

    # Millions of parameters (QA, #41): refused without parsing the header.
    oversized = prefix + "v; q=w" * 4_000_000
    with pytest.raises(FormLimitExceeded, match=PART_HEADERS_TOO_LARGE):
        parse_form(raw_form([oversized.encode() + b"\r\n\r\nterms"]), "b")


def test_a_repeated_part_name_is_kept_in_the_names() -> None:
    form = parse_form(raw_form([named("kind"), named("kind")]), "b")

    assert form.names == ["kind", "kind"]


@pytest.mark.parametrize("raw_name", ["..", ".", "a/..", "a\\.", " . "])
def test_a_folder_name_is_never_kept_as_the_file_name(raw_name: str) -> None:
    part = (
        f'Content-Disposition: form-data; name="file"; filename="{raw_name}"\r\n'
        "Content-Type: text/plain\r\n\r\nx"
    ).encode()

    assert parse_form(raw_form([part]), "b").files["file"].file_name == "document"


def test_the_content_hash_is_the_sha256_of_the_bytes() -> None:
    assert content_hash(b"[Placeholder]") == hashlib.sha256(b"[Placeholder]").hexdigest()
