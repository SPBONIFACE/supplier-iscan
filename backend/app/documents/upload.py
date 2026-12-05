"""A `multipart/form-data` body (RFC 7578), read with the standard library only.

The application has no multipart package (no new dependency, #41): the body is read up to a size
limit, split on its boundary, and each part's headers are parsed with `email`. A file part's bytes
are kept exactly as sent.

Parsing is blocking work: callers run `parse_form` off the event loop. The number of parts and the
size of each part's headers are capped, so that a crafted body (thousands of tiny parts, a header
with millions of parameters) is refused before the costly header parsing.
"""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from email.message import Message
from email.parser import HeaderParser
from email.utils import collapse_rfc2231_value

# Room for the form fields and part headers on top of the largest accepted file.
FORM_OVERHEAD_BYTES = 64 * 1024
MAX_FILE_NAME_LENGTH = 255
# A form has five fields; the caps leave room for a client that adds a few, nothing more.
MAX_PARTS = 10
MAX_PART_HEADER_BYTES = 8 * 1024
TOO_MANY_PARTS = "The form has too many parts."
PART_HEADERS_TOO_LARGE = "A part of the form has headers that are too large."
_MEDIA_TYPE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}$")
_BOUNDARY = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{1,70}$")
DEFAULT_MEDIA_TYPE = "application/octet-stream"


class MalformedForm(Exception):
    """The body is not a readable multipart/form-data body."""


class FormLimitExceeded(MalformedForm):
    """The body has too many parts, or a part's headers are too large. The message is one of the
    constants above, safe to show (it never contains client input)."""


class BodyTooLarge(Exception):
    """The body is larger than the limit."""


@dataclass(frozen=True)
class UploadedFile:
    file_name: str
    media_type: str
    content: bytes


@dataclass
class Form:
    fields: dict[str, str] = field(default_factory=dict)
    files: dict[str, UploadedFile] = field(default_factory=dict)
    # Every part name in order, duplicates included, so that a caller can refuse unknown fields.
    names: list[str] = field(default_factory=list)


def boundary_of(content_type: str) -> str:
    header = Message()
    header["content-type"] = content_type
    if header.get_content_type() != "multipart/form-data":
        raise MalformedForm("not multipart/form-data")
    boundary = header.get_param("boundary")
    if not isinstance(boundary, str) or not _BOUNDARY.match(boundary) or boundary.endswith(" "):
        raise MalformedForm("missing or invalid boundary")
    return boundary


async def read_body(chunks: AsyncIterator[bytes], limit: int) -> bytes:
    body = bytearray()
    async for chunk in chunks:
        body.extend(chunk)
        if len(body) > limit:
            raise BodyTooLarge
    return bytes(body)


def _safe_file_name(raw: str | None) -> str:
    """The base name only (no folder), without control characters, at most 255 characters."""
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(character for character in name if character.isprintable()).strip()
    name = name[:MAX_FILE_NAME_LENGTH]
    # `.` and `..` name a folder, not a file.
    return name if name not in ("", ".", "..") else "document"


def _media_type(headers: Message) -> str:
    if headers.get("content-type") is None:
        return DEFAULT_MEDIA_TYPE
    media_type = headers.get_content_type()
    return media_type if _MEDIA_TYPE.match(media_type) else DEFAULT_MEDIA_TYPE


def _param(headers: Message, name: str) -> str | None:
    value = headers.get_param(name, header="content-disposition")
    if value is None:
        return None
    return collapse_rfc2231_value(value)


def _split_part(section: bytes) -> tuple[Message, bytes]:
    # After the boundary: optional transport padding, then CRLF, headers, an empty line, content.
    line_end = section.find(b"\r\n")
    if line_end < 0 or section[:line_end].strip(b" \t"):
        raise MalformedForm("bad boundary line")
    part = section[line_end + 2 :]
    if part.startswith(b"\r\n"):
        raw_headers, content = b"", part[2:]
    else:
        # Only the first bytes are searched: headers longer than the cap are refused unparsed.
        header_end = part.find(b"\r\n\r\n", 0, MAX_PART_HEADER_BYTES + 4)
        if header_end < 0:
            if len(part) > MAX_PART_HEADER_BYTES:
                raise FormLimitExceeded(PART_HEADERS_TOO_LARGE)
            raise MalformedForm("part headers not terminated")
        raw_headers, content = part[:header_end], part[header_end + 4 :]
    # Browsers send non-ASCII file names as raw UTF-8.
    headers = HeaderParser().parsestr(raw_headers.decode("utf-8", errors="replace") + "\r\n\r\n")
    return headers, content


def parse_form(body: bytes, boundary: str) -> Form:
    delimiter = b"\r\n--" + boundary.encode("ascii")
    framed = b"\r\n" + body
    # One delimiter opens each part and one closes the body; counted before any part is parsed.
    if framed.count(delimiter) > MAX_PARTS + 1:
        raise FormLimitExceeded(TOO_MANY_PARTS)
    sections = framed.split(delimiter)
    if len(sections) < 2:
        raise MalformedForm("no boundary")
    form = Form()
    closed = False
    for section in sections[1:]:
        if section.startswith(b"--"):
            closed = True
            break
        headers, content = _split_part(section)
        if headers.get_content_disposition() != "form-data":
            raise MalformedForm("part is not form-data")
        name = _param(headers, "name")
        if not name:
            raise MalformedForm("part without a name")
        form.names.append(name)
        file_name = _param(headers, "filename")
        if file_name is not None or headers.get("content-type") is not None:
            form.files.setdefault(
                name, UploadedFile(_safe_file_name(file_name), _media_type(headers), content)
            )
        else:
            form.fields.setdefault(name, content.decode("utf-8", errors="replace"))
    if not closed:
        raise MalformedForm("body not closed")
    return form
