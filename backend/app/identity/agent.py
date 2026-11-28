"""The identity agent (F1): registry search, one model call per turn, turns appended to the session.

Boundaries that hold here:
- code makes every outbound call (registries, website check, model); the model has no tools and
  only returns an `IdentityProposal`, which code checks against the candidates it was given;
- the member's text and the registry data reach the model as data, through the prompt set
  (`PromptSet.render`), never concatenated into instructions here;
- `ask_model` is the only place that calls the model: the redaction gate of #19 wraps it, so chat
  turns, candidates and registry data reach the model redacted (and a natural person's name too);
- prompt and completion text are never logged.
"""

import ipaddress
import json
import logging
import re
import uuid
from collections.abc import Sequence
from typing import Any

from app.collection.settings import host_matches, load_collection_settings
from app.countries import Lang, country_name
from app.db import utc_now
from app.http_client import (
    FetchError,
    InvalidUrlError,
    WebsiteCheckResult,
    check_website,
    is_public_address,
    normalise_url,
)
from app.identity.candidates import (
    STATED_COUNTRY,
    comparable_name,
    entry_from_registry,
    entry_from_web,
    entry_from_website,
    fill_website_hint,
    group_for,
    unique_active_lei,
    with_hints,
)
from app.identity.services import IdentityServices
from app.identity.strings import disclosure_text, message
from app.llm_schemas import IdentityProposal
from app.models import IdentitySession
from app.prompts import PromptSet, RenderedPrompt, log_render
from app.providers import Providers, RetrievalRequest, StructuringRequest
from app.providers.metering import CallContext
from app.redaction import RedactionGate
from app.registries import RegistrySearchQuery, RegistrySearchResult
from app.registries.gleif_group import GleifEntity
from app.registries.models import MAX_HINT_LENGTH, MAX_NAME_LENGTH

logger = logging.getLogger(__name__)

MAX_CANDIDATES_TO_MODEL = 10
MAX_TURNS_TO_MODEL = 20
MAX_LINKS_PER_MESSAGE = 3
_LINK = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
_TRAILING = ".,;:!?)]}"


def new_turn(
    role: str, kind: str, text: str, candidate: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "role": role,
        "kind": kind,
        "text": text,
        "candidate": candidate,
        "created_at": utc_now().isoformat(),
    }


def ask_model(
    providers: Providers,
    gate: RedactionGate,
    rendered: RenderedPrompt,
    organisation_id: uuid.UUID,
    *,
    person_names: Sequence[str] = (),
    addresses: Sequence[str] = (),
    company_names: Sequence[str] = (),
) -> IdentityProposal:
    """The single call site of the model for the identity chat.

    The data part passes the redaction gate first (it raises `RedactionUnavailable`, and nothing is
    sent). Structured output, one retry on a schema failure (inside the client), then the typed
    error.
    """
    client = providers.structuring()
    data = gate.redact(
        rendered.data,
        person_names=person_names,
        addresses=addresses,
        company_names=company_names,
    )
    request = StructuringRequest(instructions=rendered.instructions, data=data)
    return client.structure(request, IdentityProposal, CallContext(organisation_id=organisation_id))


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    candidate: dict[str, Any] = entry["candidate"]
    return candidate


def hint_url(raw: str) -> str:
    """A member-given address as a website hint, through the guard of #15.

    The chat fetches such an address only through the guarded website check (`_check_hint`,
    `use_website`; the guarded transport vets it again at connection time); still, an address the
    guard would refuse is not kept: a private, loopback or link-local IP literal, or a local name.
    Raises `FetchError`.
    """
    url = normalise_url(raw, assume_https=True)
    host = url.host.strip("[]").lower()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise InvalidUrlError("This address is not a public website.") from None
    else:
        if not is_public_address(literal):
            raise InvalidUrlError("This address is not a public website.")
    return str(url)


def links_in(text: str) -> list[str]:
    return [match.rstrip(_TRAILING) for match in _LINK.findall(text)][:MAX_LINKS_PER_MESSAGE]


# Key of `IdentitySession.hints` where the check of the buyer's website hint is kept (never in a
# response): {hint, final_url, domain}, final_url None when the website did not respond.
WEBSITE_CHECKED = "website_checked"


def checked_hint(session: IdentitySession) -> str | None:
    """The address of the buyer's website hint once checked (#229): the check's final address, or
    None when there is no hint, it was not checked yet, or it did not respond. No request."""
    hint = session.hints.get("website")
    known = session.hints.get(WEBSITE_CHECKED)
    if not hint or not (isinstance(known, dict) and known.get("hint") == hint):
        return None
    final_url = known.get("final_url")
    return str(final_url) if final_url else None


# Key of `IdentitySession.hints` where the identity web search is kept (never in a response):
# {key, host}, host None when the search found no website for the supplier.
WEB_SEARCHED = "web_searched"
RETRIEVAL_PROMPT = "retrieval"
_INTERNAL_HINTS = (WEBSITE_CHECKED, WEB_SEARCHED)
WEB_RESULTS = 10
WEB_FOCUS = (
    "Focus: the supplier's own website and official registers naming its legal entity, "
    "in the country given"
)


def web_query_text(name: str, hints: dict[str, Any], country: str | None) -> str:
    """The supplier data of the identity web search. The name is quoted: unquoted at the end of a
    line, the name detector joins it with the next line into one span, which the company
    protection does not cover, and the name was redacted."""
    lines = [f'Company name: "{name}"']
    if hints.get("website"):
        lines.append(f"Website: {hints['website']}")
    if country:
        lines.append(f"Country: {country_name(country) or country} ({country})")
    if hints.get("sector"):
        lines.append(f"Sector: {hints['sector']}")
    lines.append(WEB_FOCUS)
    return "\n".join(lines)


NEVER_CONTACTED_REASON = "its terms do not allow automated collection, so it was not contacted."


def _guarded_website_check(raw: str, client: Any) -> WebsiteCheckResult:
    """`check_website`, except for a domain whose terms forbid automated collection (#186): it is
    not requested, and the reason says so."""
    try:
        host = normalise_url(raw, assume_https=True).host
    except FetchError:
        host = ""  # the check itself reports it
    if host and host_matches(host, load_collection_settings().never_contact_hosts):
        return WebsiteCheckResult(
            status="unreachable", failure="not_contacted", reason=NEVER_CONTACTED_REASON
        )
    return check_website(raw, client)


def _host(url: str) -> str | None:
    try:
        host = normalise_url(url, assume_https=True).host
    except Exception:  # noqa: BLE001 - an unusable address is skipped
        return None
    return host.lower().strip(".") or None


def _site(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def _name_token(name: str) -> str:
    """The name's first word of three letters or more, letters and digits only, lower case."""
    for word in re.split(r"[^0-9a-z]+", comparable_name(name).lower()):
        if len(word) >= 3:
            return word
    return ""


def _fallback_text(entry: dict[str, Any], language: str, place: str | None = None) -> str:
    web = "web" in _public(entry).get("found_in", [])
    if place:
        key = "country_mismatch_web" if web else "country_mismatch_website"
        return message(key, language, country=place)
    return message("web_proposal" if web else "website_proposal", language)


def _country_of(entry: dict[str, Any]) -> str | None:
    country = _public(entry).get("country")
    return str(country).upper() if country else None


class IdentityAgent:
    def __init__(
        self,
        prompt_set: PromptSet,
        providers: Providers,
        services: IdentityServices,
        gate: RedactionGate,
    ) -> None:
        self._prompts = prompt_set
        self._providers = providers
        self._gate = gate
        self._services = services

    # --- registry search ---------------------------------------------------------------------

    def _search(
        self,
        session: IdentitySession,
        name: str,
        hints: dict[str, Any],
        turns: list[dict[str, Any]],
    ) -> RegistrySearchResult:
        """The registry search, then the buyer's website hint checked and filled in (#229): after
        the ranking, so the list and the order of the candidates never depend on it."""
        query = RegistrySearchQuery(
            name=name[:MAX_NAME_LENGTH],
            website_hint=(hints.get("website") or None) and hints["website"][:MAX_HINT_LENGTH],
            country_hint=hints.get("country") or None,
            sector_hint=(hints.get("sector") or None) and hints["sector"][:MAX_HINT_LENGTH],
        )
        result = self._services.runner.run(self._services.registries.search(query))
        country, sector = hints.get("country"), hints.get("sector")
        session.candidates = [
            with_hints(entry_from_registry(c), country, sector) for c in result.candidates
        ]
        failed = set(result.failed_registries)
        session.registries = {
            "gleif": "unreachable" if "gleif" in failed else "ok",
            "wikidata": "unreachable" if "wikidata" in failed else "ok",
        }
        self._check_hint(session, turns)
        self._fill_hint(session)
        return result

    def _check_hint(self, session: IdentitySession, turns: list[dict[str, Any]]) -> str | None:
        """The buyer's website hint, checked once per address by the guarded client (a domain
        that forbids automated collection is not requested); the outcome is kept in the session,
        a failure is said once, with its reason. The checked address, or None."""
        hint = session.hints.get("website")
        if not hint:
            return None
        known = session.hints.get(WEBSITE_CHECKED)
        if not (isinstance(known, dict) and known.get("hint") == hint):
            result = _guarded_website_check(hint, self._services.http)
            reachable = result.status == "reachable" and result.final_url and result.final_domain
            known = {
                "hint": hint,
                "final_url": result.final_url if reachable else None,
                "domain": result.final_domain if reachable else None,
            }
            session.hints = {**session.hints, WEBSITE_CHECKED: known}
            if not reachable:
                reason = result.reason or ""
                text = message("website_hint_rejected", session.ui_language, reason=reason)
                turns.append(new_turn("assistant", "notice", text))
        return checked_hint(session)

    @staticmethod
    def _fill_hint(session: IdentitySession) -> None:
        """Every candidate without a website shows the checked hint, as given by the buyer, except
        one whose group the hint belongs to (#229). No request: the check is already made."""
        session.candidates = fill_website_hint(session.candidates, checked_hint(session))

    def _registry_notices(self, session: IdentitySession) -> list[dict[str, Any]]:
        language = session.ui_language
        down = [name for name, state in session.registries.items() if state != "ok"]
        notices: list[str] = []
        if len(down) == 2:
            notices.append(message("both_registries_down", language))
        elif down:
            notices.append(message(f"{down[0]}_down", language))
        if not session.candidates and len(down) < 2:
            notices.append(message("no_candidates", language))
        return [new_turn("assistant", "notice", text) for text in notices]

    # --- the model ---------------------------------------------------------------------------

    def _conversation(self, session: IdentitySession) -> str:
        hints = {k: v for k, v in session.hints.items() if v and k not in _INTERNAL_HINTS}
        lines = [f"supplier name: {session.name}"]
        if hints:
            lines.append(f"hints: {json.dumps(hints, ensure_ascii=False)}")
        for turn in session.transcript[-MAX_TURNS_TO_MODEL:]:
            if turn["kind"] == "disclosure":
                continue
            lines.append(f"{turn['role']}: {turn['text']}")
        return "\n".join(lines)

    def _candidates_text(self, session: IdentitySession) -> str:
        shown = [_public(entry) for entry in session.candidates[:MAX_CANDIDATES_TO_MODEL]]
        return json.dumps(shown, ensure_ascii=False)

    def _named_parties(self, session: IdentitySession) -> tuple[list[str], list[str]]:
        """Legal names to always redact (natural persons) and to protect (companies)."""
        people: list[str] = []
        companies: list[str] = []
        for entry in session.candidates:
            name = _public(entry).get("legal_name")
            if not name:
                continue
            if entry.get("natural_person"):
                people.append(name)
            elif _public(entry).get("found_in"):
                companies.append(name)
        return people, companies

    def _natural_person_addresses(self, session: IdentitySession) -> list[str]:
        """Registry addresses of the natural-person candidates: always redacted, never sent."""
        return [
            str(entry["registered_address"])
            for entry in session.candidates
            if entry.get("natural_person") and entry.get("registered_address")
        ]

    def _ask(self, session: IdentitySession) -> IdentityProposal | None:
        rendered = self._prompts.render(
            "identity",
            {
                "language": session.ui_language,
                "conversation": self._conversation(session),
                "candidates": self._candidates_text(session),
            },
        )
        log_render(rendered)
        session.prompt_set_hash = self._prompts.content_hash
        try:
            people, companies = self._named_parties(session)
            return ask_model(
                self._providers,
                self._gate,
                rendered,
                session.organisation_id,
                person_names=people,
                addresses=self._natural_person_addresses(session),
                company_names=companies,
            )
        except Exception as error:  # noqa: BLE001 - an agent failure is a turn, never a 500
            # The type only: an error message can quote the prompt or the completion.
            logger.warning("Identity agent call failed: %s", type(error).__name__)
            return None

    def parent_of(self, session: IdentitySession, chosen: dict[str, Any]) -> GleifEntity | None:
        """The ultimate (else direct) GLEIF parent of the candidate, when it is another entity
        (#142). A candidate without an LEI uses the one it would get at confirmation. A GLEIF
        failure or a missing relation gives None: the group is a courtesy, never an error."""
        lei = chosen.get("lei") or unique_active_lei(chosen, session.candidates)
        group = self._services.group
        if not lei or group is None:
            return None
        try:
            parent = self._services.runner.run(group.parent_of(lei))
        except Exception as error:  # noqa: BLE001
            logger.warning("GLEIF parent lookup failed: %s", type(error).__name__)
            return None
        if parent is None or parent.lei == lei:
            return None
        return parent

    def _group_line(self, session: IdentitySession, chosen: dict[str, Any]) -> str | None:
        """The group of the proposed candidate (#142). The parent joins the session's candidates
        so the buyer can choose it."""
        parent = self.parent_of(session, chosen)
        if parent is None:
            # The buyer's website belongs to the group of a candidate without a website (#229):
            # the group is a company of the session, shown as a GLEIF parent would be.
            company = group_for(chosen, session.candidates, checked_hint(session))
            if company is None:
                return None
            text = message(
                "group_line",
                session.ui_language,
                name=_public(company)["legal_name"],
                place=_public(company).get("country") or "",
            )
            return text.removesuffix(", ")
        entry = entry_from_registry(parent.candidate)
        if all(_public(known)["id"] != _public(entry)["id"] for known in session.candidates):
            session.candidates = [*session.candidates, entry]
            self._fill_hint(session)  # the parent may be the group the hint belongs to
        return message(
            "group_line", session.ui_language, name=parent.legal_name, place=parent.place()
        )

    def _propose(self, session: IdentitySession, turns: list[dict[str, Any]]) -> None:
        """Ask the model about the current candidates and append its turn(s)."""
        language = session.ui_language
        if not session.candidates:
            # No registry candidate: the buyer's website if it responds, else a web search.
            entry = self._fallback_entry(session, turns, session.name)
            if entry is not None:
                self._propose_entry(session, turns, entry, _fallback_text(entry, language))
            return
        proposal = self._ask(session)
        if proposal is None:
            turns.append(new_turn("assistant", "error", message("agent_failed", language)))
            return
        if proposal.off_topic:
            text = proposal.question_to_user or message("off_topic", language)
            turns.append(new_turn("assistant", "text", text))
            return
        question = proposal.question_to_user
        searched = session.name
        wanted_name = (proposal.search_name or "").strip()
        wanted_country = (proposal.country_hint or "").strip().upper()
        if len(wanted_country) == 2 and wanted_country.isascii() and wanted_country.isalpha():
            # The buyer stated the country in the chat: it wins over a registry's at confirmation.
            session.hints = {**session.hints, STATED_COUNTRY: wanted_country}
        if wanted_name and wanted_name.casefold() != session.name.casefold():
            hints = {**session.hints, "country": wanted_country or session.hints.get("country")}
            self._search(session, wanted_name, hints, turns)
            searched = wanted_name
            turns.extend(self._registry_notices(session))
            question = None  # the model's question was about the previous candidates
        by_id = {_public(entry)["id"]: entry for entry in session.candidates}
        if not session.candidates:
            # The search under the new name found nothing: the buyer's website, else a web search.
            entry = self._fallback_entry(session, turns, searched)
            if entry is not None:
                self._propose_entry(session, turns, entry, _fallback_text(entry, language))
            return
        # Code, not the model, decides what a proposal is: an unknown id falls back to the top rank.
        chosen = by_id.get(proposal.candidate_id or "") or session.candidates[0]
        wanted = self._wanted_country(session)
        repeated = session.current_candidate_id in (None, _public(chosen)["id"])
        if wanted and repeated and _country_of(chosen) not in (None, wanted):
            # The chosen candidate contradicts the buyer's country, on a first proposal or proposed
            # again after the buyer replied to it (a candidate the buyer asked for in the chat is
            # kept): propose one that fits, if any; nothing is discarded, the others stay under
            # "Show other candidates".
            fitting = next(
                (e for e in session.candidates if _country_of(e) in (None, wanted)), None
            )
            lang: Lang = "fr" if language == "fr" else "en"
            place = country_name(wanted, lang) or wanted
            if fitting is not None:
                chosen, question = fitting, None
            else:
                entry = self._fallback_entry(session, turns, searched)
                if entry is not None:
                    text = _fallback_text(entry, language, place)
                    self._propose_entry(session, turns, entry, text)
                    return
                # Nothing in the buyer's country: no proposal; the website field opens, and the
                # closest candidate is named (stating its country in the chat proposes it).
                found_in = _country_of(chosen) or ""
                other = country_name(found_in, lang) or found_in
                text = message(
                    "no_fit",
                    language,
                    country=place,
                    other=other,
                    name=_public(chosen)["legal_name"],
                )
                turns.append(new_turn("assistant", "website_rejected", text))
                return
        session.current_candidate_id = _public(chosen)["id"]
        text = question or message("confirm_question", language)
        group_line = self._group_line(session, chosen)
        if group_line:
            text = f"{text}\n{group_line}"
        # The candidate as the session now holds it: the hint's fill may have changed (#229).
        chosen = next(
            (e for e in session.candidates if _public(e)["id"] == _public(chosen)["id"]), chosen
        )
        turns.append(new_turn("assistant", "proposal", text, _public(chosen)))

    @staticmethod
    def _wanted_country(session: IdentitySession) -> str | None:
        wanted = session.hints.get(STATED_COUNTRY) or session.hints.get("country")
        return str(wanted).upper() if wanted else None

    def _website_hint_entry(
        self, session: IdentitySession, turns: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """The website the buyer gave, as a candidate, once the guarded client has checked that it
        responds (as "None of these, enter the website" does). Checked once per address: the
        outcome is kept in the session; a failure is said once, with its reason."""
        if self._check_hint(session, turns) is None:
            return None
        known = session.hints[WEBSITE_CHECKED]
        entry = with_hints(
            entry_from_website(session.name, known["final_url"], known["domain"]),
            self._wanted_country(session),
            session.hints.get("sector"),
        )
        ids = {_public(e)["id"] for e in session.candidates}
        if _public(entry)["id"] not in ids:
            session.candidates = [*session.candidates, entry]
        return entry

    def _fallback_entry(
        self, session: IdentitySession, turns: list[dict[str, Any]], name: str
    ) -> dict[str, Any] | None:
        """When no registry candidate fits: the buyer's website if it responds, else the supplier's
        website found by one web search (spec F1: candidates from registries and web retrieval)."""
        return self._website_hint_entry(session, turns) or self._web_entry(session, name)

    def _web_entry(self, session: IdentitySession, name: str) -> dict[str, Any] | None:
        """One request to the retrieval provider with the name and the hints; the supplier's website
        is the buyer's website domain if a cited address is on it, else the first cited domain that
        carries the supplier's name. Searched once per (name, hints); the outcome is kept in the
        session. Only a domain leaves this method: snippets are never shown nor stored."""
        key = json.dumps(
            [name, session.hints.get("website"), self._wanted_country(session)],
            ensure_ascii=False,
        )
        known = session.hints.get(WEB_SEARCHED)
        if not (isinstance(known, dict) and known.get("key") == key):
            host = self._search_web(session, name)
            known = {"key": key, "host": host}
            session.hints = {**session.hints, WEB_SEARCHED: known}
        host = known.get("host")
        if not host:
            return None
        entry = entry_from_web(
            name, host, self._wanted_country(session), session.hints.get("sector")
        )
        ids = {_public(e)["id"] for e in session.candidates}
        if _public(entry)["id"] not in ids:
            session.candidates = [*session.candidates, entry]
        return entry

    def _search_web(self, session: IdentitySession, name: str) -> str | None:
        text = web_query_text(name, session.hints, self._wanted_country(session))
        try:
            rendered = self._prompts.render(RETRIEVAL_PROMPT, {"supplier": text})
            query = self._gate.redact(rendered.data, company_names=[name])
            request = RetrievalRequest(rendered.instructions, query, max_results=WEB_RESULTS)
            result = self._providers.retrieval().retrieve(
                request, CallContext(organisation_id=session.organisation_id)
            )
        except Exception as error:  # noqa: BLE001 - a failed search is no candidate, never a 500
            logger.warning("Identity web search failed: %s", type(error).__name__)
            return None
        never = load_collection_settings().never_contact_hosts
        hosts = [
            h
            for h in (_host(item.url) for item in result.urls)
            if not (h and host_matches(h, never))
        ]
        website = session.hints.get("website")
        if website:
            own = _site(_host(str(website)) or "")
            for host in hosts:
                if host and own and _site(host) == own:
                    return host
        token = _name_token(name)
        for host in hosts:
            if host and token and token in _site(host).split(".")[0].replace("-", ""):
                return host
        return None

    def _propose_entry(
        self,
        session: IdentitySession,
        turns: list[dict[str, Any]],
        entry: dict[str, Any],
        text: str,
    ) -> None:
        session.current_candidate_id = _public(entry)["id"]
        turns.append(new_turn("assistant", "proposal", text, _public(entry)))

    # --- operations --------------------------------------------------------------------------

    def start(self, session: IdentitySession) -> None:
        """First turns of a new session: disclosure, registry notices, first proposal."""
        turns = [new_turn("assistant", "disclosure", disclosure_text(session.ui_language))]
        self._search(session, session.name, session.hints, turns)
        turns.extend(self._registry_notices(session))
        self._propose(session, turns)
        session.transcript = [*session.transcript, *turns]
        session.last_message_at = utc_now()

    def correct(self, session: IdentitySession, text: str) -> None:
        """A free-text correction: guard its links, search again if asked, propose again."""
        turns = [new_turn("user", "text", text)]
        hints = dict(session.hints)
        for link in links_in(text):
            try:
                hints["website"] = hint_url(link)
                break
            except FetchError:
                turns.append(
                    new_turn("assistant", "notice", message("link_ignored", session.ui_language))
                )
        hints_changed = hints != session.hints
        session.hints = hints
        session.transcript = [*session.transcript, *turns]
        proposal_turns: list[dict[str, Any]] = []
        if hints_changed or not session.candidates:
            # New hints re-rank (the registry answers are cached by name, hints never reach the
            # cache); with no candidate at all, searching again is the only way forward.
            self._search(session, session.name, session.hints, proposal_turns)
            proposal_turns.extend(self._registry_notices(session))
        self._propose(session, proposal_turns)
        session.transcript = [*session.transcript, *proposal_turns]
        session.last_message_at = utc_now()

    def use_website(self, session: IdentitySession, raw: str) -> None:
        """ "None of these": the domain is checked by the guarded client and must respond."""
        language = session.ui_language
        turns = [new_turn("user", "text", raw)]
        result = _guarded_website_check(raw, self._services.http)
        if result.status != "reachable" or not result.final_url or not result.final_domain:
            reason = result.reason or ""
            turns.append(
                new_turn(
                    "assistant",
                    "website_rejected",
                    message("website_rejected", language, reason=reason),
                )
            )
        else:
            entry = with_hints(
                entry_from_website(session.name, result.final_url, result.final_domain),
                self._wanted_country(session),
                session.hints.get("sector"),
            )
            session.candidates = [entry, *session.candidates]
            session.current_candidate_id = _public(entry)["id"]
            turns.append(
                new_turn(
                    "assistant", "proposal", message("website_proposal", language), _public(entry)
                )
            )
        session.transcript = [*session.transcript, *turns]
        session.last_message_at = utc_now()
