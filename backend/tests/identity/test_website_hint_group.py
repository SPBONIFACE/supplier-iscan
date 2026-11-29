"""#229: the buyer's website hint is kept, as the entity's website or as its group's.

Once checked, the hint fills the website of every candidate without one ("Given by you"), except
a candidate whose group the hint belongs to (the group test); at confirmation it becomes the
entity's website, or the group's website with that group recorded as the parent. The list and
the order of the candidates never depend on it. Mock site, scripted registries, fake model.
"""

from dataclasses import replace
from typing import Any

import httpx2
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.identity.candidates import (
    entry_from_registry,
    fill_website_hint,
    group_for,
    is_group_of,
)
from app.models import SupplierIdentity
from app.registries import RegistryCandidate
from app.registries.gleif_group import GleifEntity, parse_entity
from tests.identity.support import WEBSITE_HOST, candidate, found, proposal
from tests.identity.test_gleif_group import FakeGroup
from tests.identity.test_identity import Member, setup
from tests.registries.gleif_support import PARENT_LEI, SUB_LEI, lei_record

HINT = f"https://{WEBSITE_HOST}/"  # the checked address of the hint `acme.example`


def edit(value: RegistryCandidate, **values: Any) -> RegistryCandidate:
    return value.model_copy(update=values)


ENTITY = candidate(
    "Acme Flexibles Sarrebourg SAS",
    legal_name="Acme Flexibles Sarrebourg SAS",
    website=None,
    legal_form="SAS",
    lei=None,
    wikidata_id="Q10",
    registries=("wikidata",),
)
ENTITY_ID = "wd:Q10"
GROUP = candidate(
    "Acme",
    legal_name="Acme",
    website=f"https://www.{WEBSITE_HOST}",
    legal_form=None,
    lei=None,
    wikidata_id="Q11",
    registries=("wikidata",),
)
GROUP_ID = "wd:Q11"
CORVO = candidate(
    "Corvo Packaging SA",
    legal_name="Corvo Packaging SA",
    website=None,
    lei=None,
    wikidata_id="Q12",
    registries=("wikidata",),
)
CORVO_ID = "wd:Q12"


def identity(engine: Engine) -> SupplierIdentity:
    with Session(engine) as db:
        return db.scalars(select(SupplierIdentity)).one()


def confirm(member: Member, session: dict[str, Any], candidate_id: str) -> dict[str, Any]:
    response = member.call(
        "POST", f"/identity-sessions/{session['id']}/confirm", json={"candidate_id": candidate_id}
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def all_candidates(member: Member, session: dict[str, Any]) -> list[dict[str, Any]]:
    """The proposed candidate first, then "Show other candidates", as the buyer sees them."""
    proposed = [t for t in session["turns"] if t["kind"] == "proposal"][-1]["candidate"]
    listed = member.call("GET", f"/identity-sessions/{session['id']}/candidates").json()
    return [proposed, *listed["candidates"]]


def by_id(candidates: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in candidates}


# --- the group case ------------------------------------------------------------------------


def test_the_group_case_via_a_session_candidate(engine: Engine, settings: Settings) -> None:
    """The prod case of run d37f2a76, in short: the hint is the group's website."""
    _harness, member = setup(engine, settings, found(ENTITY, GROUP), model=[proposal(ENTITY_ID)])

    session = member.open(hints={"website": WEBSITE_HOST, "country": "FR"})

    turn = [t for t in session["turns"] if t["kind"] == "proposal"][-1]
    assert turn["candidate"]["id"] == ENTITY_ID
    assert "Part of group: Acme, FR" in turn["text"]
    shown = by_id(all_candidates(member, session))
    assert shown[ENTITY_ID]["website"] is None  # shown "Not given": the hint is the group's
    assert "website" not in shown[ENTITY_ID]["given_by_buyer"]
    assert shown[GROUP_ID]["website"] == f"https://www.{WEBSITE_HOST}"  # its own, kept
    assert shown[GROUP_ID]["given_by_buyer"] == []

    body = confirm(member, session, ENTITY_ID)

    assert body["candidate"]["website"] is None
    row = identity(engine)
    assert (row.website, row.group_name, row.group_website) == (None, "Acme", HINT)


def parent(name: str, website: str | None = None) -> GleifEntity:
    entity = parse_entity(lei_record(PARENT_LEI, name, "Paris", "FR", form="SE"))
    assert entity is not None
    if website is None:
        return entity
    return replace(entity, candidate=edit(entity.candidate, website=website))


SUBSIDIARY = edit(ENTITY, lei=SUB_LEI, registries=("wikidata", "gleif"))
SUBSIDIARY_ID = f"lei:{SUB_LEI}"


def test_the_group_case_via_the_gleif_parent_whose_name_wins(
    engine: Engine, settings: Settings
) -> None:
    """GLEIF gives the parent, without a website: its name wins over the session's company,
    and the hint is the group's website."""
    harness, member = setup(
        engine, settings, found(SUBSIDIARY, GROUP), model=[proposal(SUBSIDIARY_ID)]
    )
    harness.services.group = FakeGroup(parent("Acme SE"))
    session = member.open(hints={"website": WEBSITE_HOST})

    turn = [t for t in session["turns"] if t["kind"] == "proposal"][-1]
    assert "Part of group: Acme SE, Paris, FR" in turn["text"]  # the GLEIF line, as before
    assert turn["candidate"]["website"] is None

    confirm(member, session, SUBSIDIARY_ID)

    row = identity(engine)
    assert (row.website, row.group_name, row.group_website) == (None, "Acme SE", HINT)


def test_the_gleif_parents_own_website_wins_over_the_hint(
    engine: Engine, settings: Settings
) -> None:
    harness, member = setup(engine, settings, found(SUBSIDIARY), model=[proposal(SUBSIDIARY_ID)])
    group_site = f"https://www.{WEBSITE_HOST}/group"
    harness.services.group = FakeGroup(parent("Acme SE", group_site))
    session = member.open(hints={"website": WEBSITE_HOST})

    confirm(member, session, SUBSIDIARY_ID)

    row = identity(engine)
    assert (row.website, row.group_name, row.group_website) == (None, "Acme SE", group_site)


# --- the other cases at confirmation -------------------------------------------------------


def test_the_hint_becomes_the_entitys_website(engine: Engine, settings: Settings) -> None:
    """No company passes the group test: the hint is shown, then stored, as the entity's."""
    _harness, member = setup(engine, settings, found(CORVO), model=[proposal(CORVO_ID)])

    session = member.open(hints={"website": WEBSITE_HOST})

    shown = all_candidates(member, session)[0]
    assert shown["website"] == HINT and shown["given_by_buyer"] == ["website"]
    assert "Part of group" not in session["turns"][-1]["text"]

    body = confirm(member, session, CORVO_ID)

    assert body["candidate"]["given_by_buyer"] == ["website"]
    row = identity(engine)
    assert (row.website, row.group_name, row.group_website) == (HINT, None, None)


def test_a_candidate_with_its_own_website_keeps_it(engine: Engine, settings: Settings) -> None:
    own = candidate("Acme Supplies SA", website="https://acme-supplies.example")
    own_id = f"lei:{own.lei}"
    _harness, member = setup(engine, settings, found(own), model=[proposal(own_id)])

    session = member.open(hints={"website": WEBSITE_HOST})

    shown = all_candidates(member, session)[0]
    assert shown["website"] == "https://acme-supplies.example" and shown["given_by_buyer"] == []
    confirm(member, session, own_id)
    assert identity(engine).website == "https://acme-supplies.example"


def test_a_sole_trader_takes_the_hint_as_its_website_never_a_group(
    engine: Engine, settings: Settings
) -> None:
    trader = edit(
        ENTITY, legal_form="Entrepreneur individuel", legal_name="Acme Flexibles Sarrebourg"
    )
    _harness, member = setup(engine, settings, found(trader, GROUP), model=[proposal(ENTITY_ID)])

    session = member.open(hints={"website": WEBSITE_HOST})

    assert all_candidates(member, session)[0]["website"] == HINT
    assert "Part of group" not in session["turns"][-1]["text"]
    body = confirm(member, session, ENTITY_ID)

    assert body["natural_person"] is True
    row = identity(engine)
    assert (row.website, row.group_name, row.group_website) == (HINT, None, None)


# --- failing hints, and "never exclude" ----------------------------------------------------


def test_an_unreachable_hint_is_said_once_and_is_shown_on_no_candidate(
    engine: Engine, settings: Settings
) -> None:
    pages = {(WEBSITE_HOST, "/"): httpx2.Response(503)}
    _harness, member = setup(
        engine,
        settings,
        found(CORVO),
        model=[proposal(CORVO_ID), proposal(CORVO_ID)],
        pages=pages,
    )
    session = member.open(hints={"website": WEBSITE_HOST})
    after = member.call(
        "POST", f"/identity-sessions/{session['id']}/messages", json={"text": "Is it this one?"}
    ).json()

    notices = [t for t in after["turns"] if t["kind"] == "notice"]
    assert len(notices) == 1
    assert notices[0]["text"].startswith("I could not use the website you gave:")
    assert all(c["website"] is None for c in all_candidates(member, after))
    confirm(member, after, CORVO_ID)
    row = identity(engine)
    assert (row.website, row.group_name, row.group_website) == (None, None, None)


def test_a_never_contact_hint_is_not_requested(engine: Engine, settings: Settings) -> None:
    harness, member = setup(engine, settings, found(CORVO), model=[proposal(CORVO_ID)])

    session = member.open(hints={"website": "https://www.linkedin.com/company/corvo"})

    assert harness.site.seen == []
    notices = [t for t in session["turns"] if t["kind"] == "notice"]
    assert len(notices) == 1 and "not contacted" in notices[0]["text"]
    assert all(c["website"] is None for c in all_candidates(member, session))
    confirm(member, session, CORVO_ID)
    assert identity(engine).website is None


def test_the_candidates_and_their_order_do_not_depend_on_the_hint(
    engine: Engine, settings: Settings
) -> None:
    def ids(hints: dict[str, str]) -> list[str]:
        _harness, member = setup(
            engine, settings, found(CORVO, ENTITY, GROUP), model=[proposal(CORVO_ID)]
        )
        return [c["id"] for c in all_candidates(member, member.open(hints=hints))]

    assert ids({}) == ids({"website": WEBSITE_HOST}) == [CORVO_ID, ENTITY_ID, GROUP_ID]


def test_a_failing_gleif_lookup_never_blocks_confirmation(
    engine: Engine, settings: Settings
) -> None:
    harness, member = setup(engine, settings, found(SUBSIDIARY), model=[proposal(SUBSIDIARY_ID)])
    harness.services.group = FakeGroup(None, error=RuntimeError("GLEIF down"))
    session = member.open(hints={"website": WEBSITE_HOST})

    confirm(member, session, SUBSIDIARY_ID)

    assert identity(engine).website == HINT


def test_a_hint_written_in_the_chat_is_checked_and_filled(
    engine: Engine, settings: Settings
) -> None:
    _harness, member = setup(
        engine, settings, found(CORVO), model=[proposal(CORVO_ID), proposal(CORVO_ID)]
    )
    session = member.open()
    assert all_candidates(member, session)[0]["website"] is None

    after = member.call(
        "POST",
        f"/identity-sessions/{session['id']}/messages",
        json={"text": f"Their website is https://{WEBSITE_HOST}"},
    ).json()

    shown = all_candidates(member, after)[0]
    assert shown["website"] == HINT and shown["given_by_buyer"] == ["website"]


# --- the group test, unit level ------------------------------------------------------------


def entry(value: Any) -> dict[str, Any]:
    return entry_from_registry(value)


@pytest.mark.parametrize(
    ("company", "passes"),
    [
        (GROUP, True),  # its website is on the hint's host (www. ignored)
        (edit(GROUP, website=None), True),  # no website: the host's first label is its name
        (edit(GROUP, legal_name="Acme plc"), True),  # trailing legal form ignored
        (edit(GROUP, legal_name="Acmecorp", website=None), False),  # not a whole word
        (edit(GROUP, legal_name="Acmecorp"), False),
        (edit(GROUP, legal_name="Acme Flexibles Sarrebourg"), False),  # the entity's own name
        (edit(GROUP, website="https://acme-group.example"), False),  # another host
        (edit(GROUP, legal_name="Acme Flexibles", website=None), False),  # label is "acme"
        (edit(GROUP, legal_form="Entrepreneur individuel"), False),  # a natural person
    ],
)
def test_the_group_test(company: Any, passes: bool) -> None:
    assert is_group_of(entry(ENTITY), entry(company), HINT) is passes


def test_the_group_test_needs_an_entity_without_a_website_and_another_company() -> None:
    assert not is_group_of(entry(ENTITY), entry(ENTITY), HINT)
    with_site = entry(edit(ENTITY, website="https://sarrebourg.example"))
    assert not is_group_of(with_site, entry(GROUP), HINT)
    assert group_for(entry(ENTITY), [entry(GROUP)], None) is None


def test_the_fill_follows_the_current_hint() -> None:
    entries = [entry(CORVO), entry(ENTITY), entry(GROUP)]

    filled = fill_website_hint(entries, HINT)
    assert [e["candidate"]["website"] for e in filled] == [HINT, None, GROUP.website]

    other = "https://corvo.example/"
    again = fill_website_hint(filled, other)  # a new hint replaces the old fill
    assert [e["candidate"]["website"] for e in again] == [other, other, GROUP.website]
    assert fill_website_hint(again, None) == entries  # no usable hint: nothing filled
