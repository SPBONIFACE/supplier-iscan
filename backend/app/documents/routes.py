"""Published documents (openapi.yaml, tags `documents` and `admin`; spec F7; #41).

    GET  /documents                    public: every version, newest first per kind and language
    GET  /documents/{id}/file          public: the exact stored bytes
    GET  /documents/{kind}/current     public: the current version in one language
    POST /admin/document-versions      administrator: publish a version (multipart)

There is no route to edit or delete a version: a correction is a new version. The app stores and
serves the owner's files unchanged; it never writes document text itself. A file's bytes are stored
in the database (`document_contents`), in the same transaction as its version row: either both are
saved or neither is.
"""

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.activation.service import (
    ORGANISATION_DOCUMENTS,
    lock_organisation_documents,
    require_renewal,
)
from app.auth.access import PUBLIC
from app.auth.dependencies import AdministratorPrincipal, Principal, require_administrator
from app.db import DbSession, utc_now
from app.documents.service import (
    ContentUnavailable,
    all_versions,
    content_hash,
    current_version,
    stored_content,
)
from app.documents.upload import (
    FORM_OVERHEAD_BYTES,
    BodyTooLarge,
    Form,
    FormLimitExceeded,
    MalformedForm,
    boundary_of,
    parse_form,
    read_body,
)
from app.errors import SERVICE_UNAVAILABLE, InvalidField, not_found, parse_resource_id
from app.models import DocumentContent, DocumentVersion
from app.models.documents import DOCUMENT_KINDS, DOCUMENT_LANGUAGES
from app.settings_dependency import CurrentSettings

logger = logging.getLogger(__name__)

DocumentKind = Literal[
    "terms", "data_processing", "account_rules", "privacy_notice", "legal_notices"
]
Language = Literal["en", "fr"]

NOT_PUBLISHED_IN_LANGUAGE = "This document is not published in this language."
ALREADY_PUBLISHED = "This version of this document is already published in this language."
FILE_TOO_LARGE = "The file is too large."
REPEATED_FIELD = "A field of the form is sent more than once."
MAX_VERSION_LENGTH = 40
FORM_FIELDS = ("kind", "language", "version", "material", "file")

public_router = APIRouter(prefix="/documents", tags=["documents"], dependencies=[PUBLIC])
admin_router = APIRouter(
    prefix="/admin/document-versions",
    tags=["admin"],
    dependencies=[Depends(require_administrator)],
)


class DocumentVersionOut(BaseModel):
    """Mirrors components/schemas/DocumentVersion."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    kind: DocumentKind
    language: Language
    version: str
    material: bool
    content_hash: str
    published_at: datetime
    file_name: str
    media_type: str
    size_bytes: int
    current: bool


class DocumentVersionList(BaseModel):
    """Mirrors components/schemas/DocumentVersionList."""

    model_config = ConfigDict(extra="forbid")

    documents: list[DocumentVersionOut]


def version_out(version: DocumentVersion, current: bool) -> DocumentVersionOut:
    return DocumentVersionOut.model_validate(
        {
            "id": version.id,
            "kind": version.kind,
            "language": version.language,
            "version": version.version,
            "material": version.material,
            "content_hash": version.content_hash,
            "published_at": version.published_at,
            "file_name": version.file_name,
            "media_type": version.media_type,
            "size_bytes": version.size_bytes,
            "current": current,
        }
    )


@public_router.get("", response_model=DocumentVersionList)
def list_document_versions(db: DbSession) -> DocumentVersionList:
    documents: list[DocumentVersionOut] = []
    seen: set[tuple[str, str]] = set()
    for version in all_versions(db):
        group = (version.kind, version.language)
        documents.append(version_out(version, current=group not in seen))
        seen.add(group)
    return DocumentVersionList(documents=documents)


def _content_disposition(file_name: str) -> str:
    fallback = "".join(
        character if character.isascii() and character not in '"\\' else "_"
        for character in file_name
    )
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(file_name, safe='')}"


@public_router.get("/{id}/file", response_class=Response)
def get_document_file(id: str, db: DbSession) -> Response:
    version = db.scalar(select(DocumentVersion).where(DocumentVersion.id == parse_resource_id(id)))
    if version is None:
        raise not_found()
    try:
        content = stored_content(db, version)
    except ContentUnavailable:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail=SERVICE_UNAVAILABLE
        ) from None
    return Response(
        content=content,
        media_type=version.media_type,
        headers={
            "Content-Disposition": _content_disposition(version.file_name),
            "X-Content-Type-Options": "nosniff",
        },
    )


@public_router.get("/{kind}/current", response_model=DocumentVersionOut)
def get_current_document_version(
    kind: DocumentKind, lang: Language, db: DbSession
) -> DocumentVersionOut:
    version = current_version(db, kind, lang)
    if version is None:
        # Never another language's version instead.
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=NOT_PUBLISHED_IN_LANGUAGE)
    return version_out(version, current=True)


def _too_large() -> HTTPException:
    return HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail=FILE_TOO_LARGE)


def _required(fields: dict[str, str], name: str) -> str:
    value = fields.get(name, "").strip()
    if not value:
        raise InvalidField(name, f"{name.capitalize()} is required.")
    return value


def _material(raw: str) -> bool:
    value = raw.lower()
    if value not in ("true", "false"):
        raise InvalidField("material", "Material must be true or false.")
    return value == "true"


@admin_router.post("", status_code=status.HTTP_201_CREATED, response_model=DocumentVersionOut)
async def publish_document_version(
    request: Request,
    principal: AdministratorPrincipal,
    db: DbSession,
    settings: CurrentSettings,
) -> DocumentVersionOut | JSONResponse:
    limit = settings.document_max_bytes + FORM_OVERHEAD_BYTES
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise _too_large()
    try:
        boundary = boundary_of(request.headers.get("content-type", ""))
        body = await read_body(request.stream(), limit)
        # Parsing is blocking work on up to the whole body: off the event loop.
        form = await run_in_threadpool(parse_form, body, boundary)
    except BodyTooLarge:
        raise _too_large() from None
    except FormLimitExceeded as error:
        raise InvalidField("body", str(error)) from None
    except MalformedForm:
        raise InvalidField("body", "The request body must be multipart/form-data.") from None
    # The database is blocking: off the event loop.
    return await run_in_threadpool(_publish, form, principal, db, settings.document_max_bytes)


def _publish(
    form: Form,
    principal: Principal,
    db: Session,
    max_bytes: int,
) -> DocumentVersionOut | JSONResponse:
    if any(name not in FORM_FIELDS for name in form.names):
        # The field name is not echoed: it is client input.
        raise InvalidField("body", "The form has a field that is not accepted.")
    if len(set(form.names)) != len(form.names):
        # Never "first one wins": a repeated field is refused, whichever it is.
        raise InvalidField("body", REPEATED_FIELD)
    kind = _required(form.fields, "kind")
    if kind not in DOCUMENT_KINDS:
        raise InvalidField("kind", "Kind is not valid.")
    language = _required(form.fields, "language")
    if language not in DOCUMENT_LANGUAGES:
        raise InvalidField("language", "Language is not valid.")
    label = _required(form.fields, "version")
    if len(label) > MAX_VERSION_LENGTH or not label.isprintable():
        raise InvalidField("version", "Version is not valid.")
    material = _material(_required(form.fields, "material"))
    upload = form.files.get("file")
    if upload is None:
        raise InvalidField("file", "File is required.")
    if not upload.content:
        raise InvalidField("file", "File must not be empty.")
    if len(upload.content) > max_bytes:
        raise _too_large()

    existing = select(DocumentVersion.id).where(
        DocumentVersion.kind == kind,
        DocumentVersion.language == language,
        DocumentVersion.version == label,
    )
    if db.scalar(existing) is not None:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT, content={"detail": ALREADY_PUBLISHED}
        )

    version_id = uuid.uuid4()
    version = DocumentVersion(
        id=version_id,
        kind=kind,
        language=language,
        version=label,
        material=material,
        content_hash=content_hash(upload.content),
        size_bytes=len(upload.content),
        file_name=upload.file_name,
        media_type=upload.media_type,
        published_at=utc_now(),
    )
    organisation_document = kind in ORGANISATION_DOCUMENTS
    renewals: Sequence[uuid.UUID] = ()
    # One transaction: the version and its bytes are saved together or not at all, and nothing
    # already stored is touched (stored contents are never updated or deleted). A material
    # organisation document asks, in the same transaction, every organisation that accepted an
    # earlier version in this language to accept again (#41).
    try:
        if organisation_document:
            lock_organisation_documents(db)  # one after the other with activations
        db.add(version)
        db.flush()  # the version row first: its content refers to it
        db.add(DocumentContent(document_version_id=version_id, content=upload.content))
        if organisation_document and material:
            renewals = require_renewal(db, language)
        db.commit()
    except IntegrityError:
        # The same kind, language and version published at the same moment by another request.
        db.rollback()
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT, content={"detail": ALREADY_PUBLISHED}
        )
    logger.info(
        "Document version %s published by %s (%s, %s, material=%s)",
        version.id,
        principal.user_id,
        kind,
        language,
        material,
    )
    if renewals:
        logger.info("%d organisations must accept their documents again", len(renewals))
    return version_out(version, current=True)
