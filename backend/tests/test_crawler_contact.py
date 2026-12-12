"""The public crawler contact page (#238): GET /public/crawler-contact, its settings and its
owner-supplied content file. Only marked placeholders are used as texts."""

import json
import logging
import re
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from app.config import (
    CRAWLER_CONTACT_EMAIL,
    CRAWLER_CONTACT_URL,
    ConfigurationError,
    Settings,
    load_settings,
)
from app.crawl.permissions import crawler_user_agent
from app.crawler_contact import EXAMPLE_FILE
from app.main import create_app
from tests.contract.test_openapi_contract import load_contract, response_validator
from tests.support import (
    CRAWLER_CONTACT_EMAIL as EMAIL,
)
from tests.support import (
    CRAWLER_CONTACT_URL as URL,
)
from tests.support import (
    LOCAL_ORIGIN,
    make_client,
)

REPOSITORY = Path(__file__).resolve().parents[2]
PATH = "/public/crawler-contact"
PLACEHOLDER = re.compile(r"^\[Placeholder: .+, to be supplied by the owner\]$")


def contact_settings(**changes: object) -> Settings:
    base = Settings(
        database_url=None,
        allowed_origins=(LOCAL_ORIGIN,),
        run_budget_eur=Decimal(5),
        crawler_contact_url=URL,
        crawler_contact_email=EMAIL,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def client_with(settings: Settings) -> TestClient:
    return make_client(settings=settings)


# --- The endpoint ---------------------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_the_page_content_is_public_and_matches_the_contract(lang: str) -> None:
    response = client_with(contact_settings()).get(PATH, params={"lang": lang})

    assert response.status_code == 200
    body = response.json()
    response_validator(load_contract(), PATH, "get", 200).validate(body)
    assert body["language"] == lang
    assert body["service_name"] == "Supplier iScan"
    assert body["user_agent"] == crawler_user_agent(URL)
    assert body["user_agent"] == f"SupplierIScan/1.0 (+{URL})"
    assert body["contact_url"] == URL
    assert body["contact_email"] == EMAIL
    # The shipped texts are marked placeholders, in the requested language.
    assert PLACEHOLDER.match(body["crawler_statement"])
    assert PLACEHOLDER.match(body["takedown_procedure"])
    assert f"({lang})" in body["crawler_statement"]
    assert f"({lang})" in body["takedown_procedure"]


@pytest.mark.parametrize("query", [{}, {"lang": "de"}, {"lang": ""}])
def test_a_missing_or_unknown_language_is_refused(query: dict[str, str]) -> None:
    response = client_with(contact_settings()).get(PATH, params=query)

    assert response.status_code == 422
    response_validator(load_contract(), PATH, "get", 422).validate(response.json())


def test_an_application_started_without_its_contact_settings_answers_503() -> None:
    """Startup refuses this case; a test application whose startup did not run shows the answer."""
    response = client_with(contact_settings(crawler_contact_email=None)).get(
        PATH, params={"lang": "en"}
    )

    assert response.status_code == 503
    response_validator(load_contract(), PATH, "get", 503).validate(response.json())


def test_the_contract_declares_the_operation_public() -> None:
    operation = load_contract()["paths"][PATH]["get"]

    assert "security" not in operation
    assert set(operation["responses"]) == {"200", "422", "503"}


def test_the_owner_file_is_returned_unchanged(tmp_path: Path) -> None:
    texts = {
        language: {
            "crawler_statement": f"[Placeholder: crawler statement ({language}), paragraph 1, "
            "to be supplied by the owner]\n\n"
            "[Placeholder: paragraph 2, to be supplied by the owner]",
            "takedown_procedure": f"[Placeholder: takedown procedure ({language}), "
            "to be supplied by the owner]  ",
        }
        for language in ("en", "fr")
    }
    file = tmp_path / "crawler-contact-text.json"
    file.write_text(json.dumps({"_comment": "test", **texts}), encoding="utf-8")

    client = client_with(contact_settings(crawler_contact_text_file=str(file)))
    body = client.get(PATH, params={"lang": "fr"}).json()

    assert body["crawler_statement"] == texts["fr"]["crawler_statement"]
    assert body["takedown_procedure"] == texts["fr"]["takedown_procedure"]


# --- Startup -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"crawler_contact_email": None}, [CRAWLER_CONTACT_EMAIL]),
        ({"crawler_contact_url": None}, [CRAWLER_CONTACT_URL]),
        (
            {"crawler_contact_email": None, "crawler_contact_url": None},
            [CRAWLER_CONTACT_URL, CRAWLER_CONTACT_EMAIL],
        ),
    ],
)
def test_startup_stops_without_the_contact_address_or_url(
    changes: dict[str, object], named: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(contact_settings(**changes))

    with (
        caplog.at_level(logging.ERROR, logger="app.main"),
        pytest.raises(ConfigurationError) as stopped,
    ):
        with TestClient(app):
            pass

    for name in named:
        assert name in str(stopped.value)
    assert "Startup stopped" in caplog.text


def test_startup_runs_with_both_settings() -> None:
    with TestClient(create_app(contact_settings())) as client:
        assert client.get(PATH, params={"lang": "en"}).status_code == 200


def _write(tmp_path: Path, content: str) -> str:
    file = tmp_path / "crawler-contact-text.json"
    file.write_text(content, encoding="utf-8")
    return str(file)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        json.dumps({"en": {"crawler_statement": "[Placeholder: x]"}}),
        json.dumps(
            {
                "en": {"crawler_statement": "[Placeholder: x]", "takedown_procedure": "  "},
                "fr": {"crawler_statement": "[Placeholder: x]", "takedown_procedure": "[x]"},
            }
        ),
        json.dumps(
            {
                language: {
                    "crawler_statement": "[Placeholder: x]",
                    "takedown_procedure": "[Placeholder: x]",
                    "deadline": "[Placeholder: x]",
                }
                for language in ("en", "fr")
            }
        ),
    ],
    ids=["empty", "not-json", "no-french", "blank-text", "unknown-field"],
)
def test_an_invalid_content_file_stops_startup_naming_it(tmp_path: Path, content: str) -> None:
    path = _write(tmp_path, content)

    with pytest.raises(ConfigurationError) as stopped:
        create_app(contact_settings(crawler_contact_text_file=path))

    assert "Crawler contact text file" in str(stopped.value)
    assert path in str(stopped.value)


def test_a_missing_content_file_stops_startup_naming_it(tmp_path: Path) -> None:
    path = str(tmp_path / "absent.json")

    with pytest.raises(ConfigurationError, match="Crawler contact text file .*absent.json"):
        create_app(contact_settings(crawler_contact_text_file=path))


def test_the_shipped_example_holds_only_marked_placeholders() -> None:
    data = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))

    assert "PLACEHOLDER" in data["_comment"]
    for language in ("en", "fr"):
        for text in data[language].values():
            assert PLACEHOLDER.match(text)


# --- Settings ------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["crawler@iscan.example", " rights@sub.iscan.example "])
def test_a_contact_address_is_accepted(value: str) -> None:
    assert load_settings({CRAWLER_CONTACT_EMAIL: value}).crawler_contact_email == value.strip()


def test_an_empty_contact_address_is_unset() -> None:
    assert load_settings({CRAWLER_CONTACT_EMAIL: "  "}).crawler_contact_email is None


@pytest.mark.parametrize(
    "value",
    [
        "crawler",
        "crawler@localhost",
        "@iscan.example",
        "a@b@iscan.example",
        "Crawler <crawler@iscan.example>",
        "crawler@iscan.example, other@iscan.example",
        "crawler@iscan .example",
        "crawler@iscan.example\nBcc: x@iscan.example",
        "crawler\u0000@iscan.example",
        "x" * 250 + "@iscan.example",
    ],
)
def test_a_bad_contact_address_stops_startup_without_echoing_it(value: str) -> None:
    with pytest.raises(ConfigurationError) as stopped:
        load_settings({CRAWLER_CONTACT_EMAIL: value})

    assert CRAWLER_CONTACT_EMAIL in str(stopped.value)
    assert value.strip() not in str(stopped.value)


# --- The User-Agent links to the contact page ----------------------------------------------------


def _frontend_contact_route() -> str:
    source = (REPOSITORY / "frontend" / "src" / "auth" / "paths.ts").read_text(encoding="utf-8")
    found = re.search(r'export const CRAWLER_CONTACT_PATH = "([^"]+)";', source)
    assert found, "CRAWLER_CONTACT_PATH is not defined in frontend/src/auth/paths.ts"
    return found.group(1)


def _compose_contact_urls() -> list[str]:
    compose = (REPOSITORY / "docker-compose.yml").read_text(encoding="utf-8")
    return re.findall(r"CRAWLER_CONTACT_URL: \$\{CRAWLER_CONTACT_URL:-([^}]+)\}", compose)


def _same_path(left: str, right: str) -> bool:
    """Equal paths, a trailing slash tolerated."""
    return (left.rstrip("/") or "/") == (right.rstrip("/") or "/")


def test_the_user_agent_url_is_the_contact_page_route() -> None:
    """The URL in crawler_user_agent() is the frontend route of the contact page (trailing slash
    tolerated), for the local configuration and for any URL that ends on that route."""
    route = _frontend_contact_route()
    urls = _compose_contact_urls()
    # The API, which serves the page, and the worker, which crawls, use the same address.
    assert len(urls) == 2
    assert len(set(urls)) == 1

    for url in [*urls, f"https://iscan.example{route}", f"https://iscan.example{route}/"]:
        agent = crawler_user_agent(url)
        linked = re.fullmatch(r"SupplierIScan/1\.0 \(\+(\S+)\)", agent)
        assert linked, agent
        assert _same_path(urlsplit(linked.group(1)).path, route)


def test_the_route_check_catches_a_different_path() -> None:
    # Guards the comparison above.
    assert _same_path("/crawler/", "/crawler")
    assert not _same_path("/contact", "/crawler")
    assert not _same_path("/crawler/x", "/crawler")
