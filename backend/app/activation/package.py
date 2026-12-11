"""The accepted package of an organisation (#41; spec F7): one ZIP archive, built with the Python
standard library, holding the exact accepted document files and `acceptance.json`.

Each file is the stored content, checked against its recorded SHA-256 before it is packaged
(`app.documents.service.stored_content`): a damaged content is never sent. The archive paths are
made by the server (`<kind>.<language>` plus a short extension taken from the published file
name), never the published file name itself; `acceptance.json` gives each file's path, kind,
version and hash. The app does not send the package: the administrator does.
"""

import io
import json
import re
import zipfile
from collections.abc import Sequence
from datetime import UTC
from pathlib import PurePosixPath
from typing import Any

from app.models import Acceptance, DocumentVersion

MANIFEST = "acceptance.json"
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}")


def archive_path(version: DocumentVersion) -> str:
    suffix = PurePosixPath(version.file_name.replace("\\", "/")).suffix
    extension = suffix.lower() if _EXTENSION.fullmatch(suffix) else ""
    return f"{version.kind}.{version.language}{extension}"


def manifest(acceptance: Acceptance, versions: Sequence[DocumentVersion]) -> dict[str, Any]:
    return {
        "acceptance": {
            "id": str(acceptance.id),
            "kind": acceptance.kind,
            "organisation_id": str(acceptance.organisation_id),
            "user_id": str(acceptance.user_id),
            "legal_entity": acceptance.legal_entity,
            "authority_statement": acceptance.authority_statement,
            "document_version_ids": [
                str(version_id) for version_id in acceptance.document_version_ids
            ],
            "language": acceptance.language,
            "accepted_at": acceptance.accepted_at.astimezone(UTC).isoformat(),
        },
        "documents": [
            {
                "id": str(version.id),
                "kind": version.kind,
                "language": version.language,
                "version": version.version,
                "material": version.material,
                "content_hash": version.content_hash,
                "published_at": version.published_at.astimezone(UTC).isoformat(),
                "file_name": version.file_name,
                "media_type": version.media_type,
                "size_bytes": version.size_bytes,
                "path": archive_path(version),
            }
            for version in versions
        ],
    }


def build_package(
    acceptance: Acceptance, documents: Sequence[tuple[DocumentVersion, bytes]]
) -> bytes:
    """The archive: each document under its path, then `acceptance.json`. Entries carry the time
    of the acceptance, so that the same acceptance always gives the same archive."""
    stamp = acceptance.accepted_at.astimezone(UTC).timetuple()[:6]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for version, content in documents:
            archive.writestr(_entry(archive_path(version), stamp), content)
        body = json.dumps(
            manifest(acceptance, [version for version, _ in documents]),
            ensure_ascii=False,
            indent=2,
        )
        archive.writestr(_entry(MANIFEST, stamp), body.encode("utf-8"))
    return buffer.getvalue()


def _entry(name: str, stamp: tuple[int, ...]) -> zipfile.ZipInfo:
    entry = zipfile.ZipInfo(
        name, date_time=(stamp[0], stamp[1], stamp[2], stamp[3], stamp[4], stamp[5])
    )
    entry.compress_type = zipfile.ZIP_DEFLATED
    entry.external_attr = 0o644 << 16
    return entry
