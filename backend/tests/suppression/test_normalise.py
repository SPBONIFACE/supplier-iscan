"""#46: the stored form of suppression entries (invented domains and names only)."""

import pytest

from app.suppression.domains import MalformedDomain, ascii_domain, normalise_domain
from app.suppression.names import clean_name, name_key


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("forum-usinage.example", "forum-usinage.example"),
        ("  Forum-Usinage.EXAMPLE.  ", "forum-usinage.example"),
        ("https://WWW.Bücher.example/x", "xn--bcher-kva.example"),
        ("xn--bcher-kva.example", "xn--bcher-kva.example"),
        ("bücher.example", "xn--bcher-kva.example"),
        ("http://user@shop.annuaire.example:8443/path?q=1#top", "shop.annuaire.example"),
        ("annuaire.example/some/page", "annuaire.example"),
        ("www.example", "www.example"),  # nothing would be left without the `www`
        ("www.www.annuaire.example", "www.annuaire.example"),
        ("a-1.b2.example", "a-1.b2.example"),
    ],
)
def test_a_domain_is_stored_in_the_form_the_crawler_matches(raw: str, stored: str) -> None:
    assert normalise_domain(raw) == stored


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "annuaire",  # a single label
        "not a domain.example",
        "-bad.example",
        "bad-.example",
        "under_score.example",
        "double..dot.example",
        "192.0.2.10",  # an address, not a domain
        "[2001:db8::1]",
        "https://",
        "annuaire.example:port",
        ("a" * 64) + ".example",  # a label over 63 characters
        ".".join(["abcdefghi"] * 26) + ".example",  # over 253 characters
        "mailto:someone",
    ],
)
def test_a_malformed_domain_is_refused(raw: str) -> None:
    with pytest.raises(MalformedDomain) as raised:
        normalise_domain(raw)
    assert raw.strip() == "" or raw not in str(raised.value)  # the value is never in the message


def test_a_crawled_host_is_compared_in_ascii_form() -> None:
    assert ascii_domain("Bücher.Example.") == "xn--bcher-kva.example"
    assert ascii_domain("shop.annuaire.example") == "shop.annuaire.example"


def test_a_name_is_stored_trimmed_with_single_spaces() -> None:
    assert clean_name("  Orla   Quennevic\t") == "Orla Quennevic"


def test_names_are_the_same_entry_ignoring_case_accents_and_spacing() -> None:
    assert name_key("Maëlle  Ternier") == name_key("maelle ternier") == name_key(" MAËLLE TERNIER ")
    assert name_key("Maëlle Ternier") != name_key("Maëlle Terniers")
    assert name_key("李明华") == name_key(" 李明华 ")
