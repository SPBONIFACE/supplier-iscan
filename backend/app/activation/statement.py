"""The authority statement a representative confirms at activation (#41).

It is regulatory text supplied by the owner from reviewed sources, never written here: it is read
from a content file (`AUTHORITY_STATEMENT_FILE`, the shipped marked placeholder when unset) at
startup, validated against its published schema, so that changing it needs no code change. An
invalid or missing file stops startup, naming it. The acceptance records the statement exactly as
it was shown.
"""

from pathlib import Path

from fastapi import Request

from app.config import Settings
from app.content import CONTENT_DIR, load_content_file

EXAMPLE_FILE = CONTENT_DIR / "authority-statement.example.json"
SCHEMA = "authority-statement.schema.json"
LANGUAGES = ("en", "fr")


def load_authority_statements(settings: Settings) -> dict[str, str]:
    """The statement per language. Raises ConfigurationError for an invalid or missing file."""
    path = Path(settings.authority_statement_file) if settings.authority_statement_file else None
    document = load_content_file(path or EXAMPLE_FILE, SCHEMA, "Authority statement file")
    return {language: str(document[language]) for language in LANGUAGES}


def authority_statements(request: Request) -> dict[str, str]:
    """FastAPI dependency: the statements loaded at startup."""
    statements: dict[str, str] = request.app.state.authority_statements
    return statements
