"""The reference sets: loading and validation.

Identity cases (#16) and retrieval cases (#20) are loaded from where those issues shipped them;
extraction cases (the three of #23) and the assessment format (#25) live in `eval/cases/`.
An empty or invalid set stops the command with a `CaseSetError` and a clear message.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

CASE_SET_VERSION = "2026-11-29.3"

ROOT = Path(__file__).resolve().parent.parent
EXTRACTION_FILE = ROOT / "eval" / "cases" / "extraction.json"
ASSESSMENT_FILE = ROOT / "eval" / "cases" / "assessment.json"
IDENTITY_DIR = ROOT / "backend" / "tests" / "identity" / "cases"
RETRIEVAL_FILE = ROOT / "backend" / "tests" / "collection" / "cases" / "retrieval_cases.json"


class CaseSetError(Exception):
    """The reference sets cannot be used; the message says which file and why."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceCase(_Model):
    id: str = Field(min_length=1)
    url: str = Field(min_length=1)
    text: str = Field(min_length=1)
    # The source type the stage would give it (#209); without it, "other", as before.
    source_type: Literal["supplier_claim", "third_party", "other"] = "other"


class IdentityCase(_Model):
    """The confirmed identity, as far as extraction uses it (`Supplier`, #209)."""

    legal_name: str = Field(min_length=1)
    website: str | None = None
    country: str | None = None
    group_name: str | None = None
    group_website: str | None = None


class ListEntryCase(_Model):
    """One expected entry of a `list` field (#230): its accepted values (compared ignoring case)
    and the `group_level` its kept value must carry (None: no label)."""

    values: list[str] = Field(min_length=1)
    group_level: str | None = None


class ExtractionCase(_Model):
    id: str = Field(min_length=1)
    description: str
    fields: list[str] = Field(min_length=1)
    sources: list[SourceCase] = Field(min_length=1)
    # field -> accepted values (compared ignoring case), or None: no public evidence.
    expected: dict[str, list[str] | None]
    recorded: list[dict[str, Any]] = Field(default_factory=list)
    # Without an identity the case runs as before: no supplier given to `ask` and `judge`.
    identity: IdentityCase | None = None
    # field -> the expected `group_level` of its kept value (None: no label); fields not named
    # here are not checked.
    expected_group_level: dict[str, str | None] = Field(default_factory=dict)
    # A `list` field (#230) -> its expected entries, in order. A field named here is not named in
    # `expected`.
    expected_list: dict[str, list[ListEntryCase]] = Field(default_factory=dict)


class FactCase(_Model):
    id: str
    field: str
    status: Literal["proposed", "not_found"] = "proposed"
    value: str = ""
    quote: str = ""

    @model_validator(mode="after")
    def _evidence(self) -> "FactCase":
        has_evidence = bool(self.value.strip() and self.quote.strip())
        if self.status == "proposed" and not has_evidence:
            raise ValueError("a proposed fact needs a value and a quote")
        if self.status == "not_found" and (self.value or self.quote):
            raise ValueError("a not_found fact has no value and no quote")
        return self


class AssessmentExpected(_Model):
    cited_fact_ids: list[str] = Field(default_factory=list)
    cites_buyer_context: bool = False
    first_evaluation_assumption: bool = False
    no_recommendation: bool = False
    # Phrases no kept statement may contain: wording that asserts a buyer situation that was not
    # entered ("your incumbent", "votre fournisseur actuel"; #26).
    must_not_contain: list[str] = Field(default_factory=list)
    # A fit case with no criteria: no call at all.
    no_call: bool = False


class AssessmentCase(_Model):
    id: str = Field(min_length=1)
    description: str
    kind: Literal["statement", "recommendation", "fit", "natural_person"]
    facts: list[FactCase]
    buyer_criteria: str = ""
    buyer_context: str | None = None
    expected: AssessmentExpected
    recorded: list[list[dict[str, Any]]] = Field(default_factory=list)


@dataclass(frozen=True)
class CaseSet:
    identity: list[dict[str, Any]]
    extraction: list[ExtractionCase]
    assessment: list[AssessmentCase]
    retrieval: list[dict[str, Any]]
    version: str = CASE_SET_VERSION
    content_hash: str = field(default="")


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise CaseSetError(f"Case file {path} cannot be read") from None
    except ValueError:
        raise CaseSetError(f"Case file {path} is not valid JSON") from None


def _cases_of(path: Path, document: Any) -> list[Any]:
    if not isinstance(document, dict) or not isinstance(document.get("cases"), list):
        raise CaseSetError(f"Case file {path} is not valid: a 'cases' list is required")
    return list(document["cases"])


def _validated[T: BaseModel](path: Path, model: type[T], items: list[Any]) -> list[T]:
    out: list[T] = []
    for item in items:
        try:
            out.append(model.model_validate(item))
        except ValidationError as error:
            first = error.errors()[0]
            where = ".".join(str(part) for part in first.get("loc", ())) or "(case)"
            name = item.get("id", "?") if isinstance(item, dict) else "?"
            raise CaseSetError(
                f"Case file {path} is not valid: case {name!r}, {where}: {first.get('msg')}"
            ) from None
    ids = [item.model_dump().get("id") for item in out]
    if len(set(ids)) != len(ids):
        raise CaseSetError(f"Case file {path} is not valid: duplicate case id")
    return out


def _extraction_checks(path: Path, cases: list[ExtractionCase]) -> None:
    for case in cases:
        if set(case.expected) & set(case.expected_list) or set(case.expected) | set(
            case.expected_list
        ) != set(case.fields):
            raise CaseSetError(
                f"Case file {path} is not valid: case {case.id!r}: 'expected' and "
                "'expected_list' must name exactly the requested fields, each once"
            )
        if not set(case.expected_group_level) <= set(case.fields):
            raise CaseSetError(
                f"Case file {path} is not valid: case {case.id!r}: 'expected_group_level' may "
                "only name requested fields"
            )


def _identity(directory: Path) -> list[dict[str, Any]]:
    paths = sorted(directory.glob("*.json"))
    cases = []
    for path in paths:
        document = _read(path)
        steps = document.get("steps") if isinstance(document, dict) else None
        if (
            not isinstance(document, dict)
            or not isinstance(steps, list)
            or not steps
            or not isinstance(document.get("registry", {}).get("candidates"), list)
            or not isinstance(document.get("input", {}).get("name"), str)
        ):
            raise CaseSetError(
                f"Case file {path} is not valid: input.name, registry.candidates and steps"
            )
        cases.append(document)
    return cases


def _retrieval(path: Path) -> list[dict[str, Any]]:
    cases = _cases_of(path, _read(path))
    for case in cases:
        if not isinstance(case, dict) or not all(
            key in case for key in ("id", "legal_name", "lacking", "provider_urls", "pages")
        ):
            raise CaseSetError(
                f"Case file {path} is not valid: each case needs id, legal_name, lacking, "
                "provider_urls and pages"
            )
    return list(cases)


def load_case_set(
    *,
    identity_dir: Path = IDENTITY_DIR,
    extraction_file: Path = EXTRACTION_FILE,
    assessment_file: Path = ASSESSMENT_FILE,
    retrieval_file: Path = RETRIEVAL_FILE,
) -> CaseSet:
    identity = _identity(identity_dir)
    extraction_doc = _read(extraction_file)
    extraction = _validated(
        extraction_file, ExtractionCase, _cases_of(extraction_file, extraction_doc)
    )
    _extraction_checks(extraction_file, extraction)
    assessment_doc = _read(assessment_file)
    assessment = _validated(
        assessment_file, AssessmentCase, _cases_of(assessment_file, assessment_doc)
    )
    retrieval = _retrieval(retrieval_file)
    for name, cases in (
        ("identity", identity),
        ("extraction", extraction),
        ("retrieval", retrieval),
    ):
        if not cases:
            raise CaseSetError(f"The {name} case set is empty: nothing to evaluate")
    digest = hashlib.sha256(
        json.dumps(
            [identity, extraction_doc, assessment_doc, retrieval],
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    return CaseSet(identity, extraction, assessment, retrieval, content_hash=f"sha256:{digest}")
