"""#229: an entity without a website of its own has its group's website crawled in its place.

The group's pages are the group's own claim, labelled "Group level" at extraction (#195, see
tests/extraction/test_group_level.py::test_the_groups_own_website_is_the_groups_claim); here,
only what the collector fetches, within which limits, and the "identity to verify" flag.
"""

import httpx2

from app.collection.settings import CollectionSettings
from tests.collection.support import HOST, OTHER, html, make_collector

ENTITY = "Acme Flexibles Sarrebourg SAS"
GROUP = "Acme"
GROUP_SITE = f"https://{HOST}/"


def group_pages() -> dict[tuple[str, str], httpx2.Response]:
    return {
        (HOST, "/"): html(
            "<h1>Acme, global packaging</h1><a href='/about'>About</a>"
            "<a href='/sustainability'>Sustainability</a><a href='/quality'>Quality</a>"
        ),
        (HOST, "/about"): html("<p>Acme employs 41000 people worldwide.</p>"),
        (HOST, "/sustainability"): html("<p>Acme reports on its emissions.</p>"),
        (HOST, "/quality"): html("<p>Acme plants are ISO 9001 certified.</p>"),
    }


def hosts(site: object) -> set[str]:
    return {seen.host_header for seen in site.seen}  # type: ignore[attr-defined]


def test_without_a_website_the_groups_website_is_crawled_like_a_supplier_website() -> None:
    collector, site, stored, _sleeps, _ = make_collector(group_pages())

    result = collector.collect(None, ENTITY, None, GROUP, GROUP_SITE)

    assert {record.url for record in stored} == {
        GROUP_SITE,
        f"https://{HOST}/about",
        f"https://{HOST}/sustainability",
        f"https://{HOST}/quality",
    }
    assert hosts(site) == {HOST}
    # The group's pages never confirm the entity's identity: the rule of an entity without a
    # website applies (sources were found, none from a website of its own).
    assert result.identity_to_verify


def test_the_groups_website_is_crawled_within_the_page_limit() -> None:
    settings = CollectionSettings(
        max_pages=2, reserved_independent=0, min_delay_seconds=0, backoff_seconds=0
    )
    collector, _site, stored, _sleeps, _ = make_collector(group_pages(), settings)

    collector.collect(None, ENTITY, None, GROUP, GROUP_SITE)

    assert len(stored) == 2


def test_the_groups_website_is_crawled_within_the_request_limit() -> None:
    settings = CollectionSettings(max_attempts=2, min_delay_seconds=0, backoff_seconds=0)
    collector, _site, _stored, _sleeps, _ = make_collector(group_pages(), settings)

    result = collector.collect(None, ENTITY, None, GROUP, GROUP_SITE)

    assert result.attempts == 2
    assert any(failure.kind == "attempt_cap" for failure in result.failures)


def test_an_entity_with_its_own_website_does_not_get_its_groups_website_crawled() -> None:
    pages = {
        (OTHER, "/"): html("<h1>Acme Flexibles Sarrebourg SAS</h1>"),
        **group_pages(),
    }
    collector, site, stored, _sleeps, _ = make_collector(pages)

    result = collector.collect(f"https://{OTHER}/", ENTITY, None, GROUP, GROUP_SITE)

    assert hosts(site) == {OTHER}
    assert [record.url for record in stored] == [f"https://{OTHER}/"]
    assert not result.identity_to_verify


def test_a_group_website_without_a_group_name_is_not_crawled() -> None:
    collector, site, stored, _sleeps, _ = make_collector(group_pages())

    collector.collect(None, ENTITY, None, None, GROUP_SITE)

    assert site.seen == [] and stored == []
