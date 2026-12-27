"""The French register source of a run: what the State publishes about a French company.

The SIREN comes from the GLEIF record of the confirmed identity, never from a search by name, so
the source is about the confirmed entity and no other. Stored right after the GLEIF source. The
text is plain, labelled lines in French, the register's language, with the source named as its
licence asks. When the register cannot be read the run goes on and the failure log says so.
"""

import asyncio
import logging
from collections.abc import Callable

from app.collection.failures import Failure, Kind, make_failure
from app.collection.gleif_source import TIMEOUT_FACTOR, shared_cache
from app.collection.source_store import SourceRecord
from app.db import utc_now
from app.http_client import GuardedClient
from app.registries.french_register import FrenchCompany, fetch_company, siren_of
from app.registries.guarded_fetch import GuardedFetch
from app.registries.http import Fetch, PoliteHttpClient, RegistryUnavailable
from app.registries.service import build_gleif_group_client
from app.registries.settings import RegistrySettings, load_registry_settings

logger = logging.getLogger(__name__)

COMPANY_PAGE = "https://annuaire-entreprises.data.gouv.fr/entreprise/{siren}"
UNAVAILABLE_MESSAGE = (
    "The French company register could not be read, so the run went on without it."
)


def company_page(siren: str) -> str:
    return COMPANY_PAGE.format(siren=siren)


def _figure(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def render_company(company: FrenchCompany) -> str:
    """Staff and accounts name the company: they are its own, not its group's."""
    name = company.name
    lines = [f"Raison sociale : {name}", f"SIREN : {company.siren}"]
    if company.active:
        lines.append("État administratif : entreprise en activité")
    else:
        since = f" depuis le {company.closed_on}" if company.closed_on else ""
        lines.append(f"État administratif : entreprise cessée{since}")
    if company.legal_form:
        lines.append(f"Forme juridique : {company.legal_form}")
    if company.created_on:
        lines.append(f"Date de création de {name} (France) : {company.created_on}")
    if company.address:
        lines.append(f"Adresse du siège social : {company.address}")
    if company.staff:
        year = f" en {company.staff_year}" if company.staff_year else ""
        lines.append(f"Effectif salarié de {name}{year} : {company.staff}")
    if company.open_sites is not None:
        lines.append(f"Établissements ouverts de {name} en France : {company.open_sites}")
    if company.turnover is not None:
        lines.append(
            f"Chiffre d'affaires de {name} en {company.accounts_year} : "
            f"{_figure(company.turnover)} EUR"
        )
    if company.net_result is not None:
        lines.append(
            f"Résultat net de {name} en {company.accounts_year} : {_figure(company.net_result)} EUR"
        )
    lines.append("Source : Annuaire des Entreprises (INSEE, INPI), Licence Ouverte 2.0")
    return "\n".join(lines)


def _failure(siren: str, error: Exception) -> Failure:
    reason = error.reason if isinstance(error, RegistryUnavailable) else "timeout"
    kind: Kind = "timeout" if reason == "timeout" else "unreachable"
    if reason.startswith("HTTP ") or reason == "rate limited":
        kind = "http_error"
    return make_failure(company_page(siren), "retrieval", kind, message=UNAVAILABLE_MESSAGE)


async def _siren(lei: str, fetch: Fetch, settings: RegistrySettings) -> str | None:
    """From the GLEIF record, already in the cache when the GLEIF source was stored."""
    client = build_gleif_group_client(settings, fetch, shared_cache(settings))
    entity = await client.record(lei)
    if entity is None or entity.country != "FR":
        return None
    return siren_of(entity.registered_as)


def _read(
    lei: str, fetch: Fetch, settings: RegistrySettings
) -> tuple[SourceRecord | None, Failure | None]:
    limit = settings.timeout_seconds * TIMEOUT_FACTOR
    try:
        siren = asyncio.run(asyncio.wait_for(_siren(lei, fetch, settings), limit))
    except (RegistryUnavailable, TimeoutError):
        return None, None  # GLEIF is down: the GLEIF source has logged it
    if siren is None:
        return None, None
    headers = {"User-Agent": settings.user_agent, "Accept": "application/json"}
    try:
        company = asyncio.run(
            asyncio.wait_for(
                fetch_company(PoliteHttpClient("french_register", fetch, headers), siren), limit
            )
        )
    except (RegistryUnavailable, TimeoutError) as error:
        logger.warning("French register source skipped: %s", type(error).__name__)
        return None, _failure(siren, error)
    if company is None:
        logger.info("The French register has no public company record for this entity")
        return None, None
    text = render_company(company)
    return SourceRecord(company_page(siren), utc_now(), "text/plain", text), None


def store_french_source(
    lei: str | None,
    natural_person: bool,
    store: Callable[[SourceRecord], None],
    fetch: Fetch | None = None,
) -> Failure | None:
    """Stores the register's source of a French company that has an LEI. Returns the failure to
    log, if any. Never raises because of the register, and never asks about a natural person.
    ``fetch`` is for tests; by default the guarded client of #15 is used."""
    if not lei or natural_person:
        return None
    settings = load_registry_settings()
    try:
        if fetch is not None:
            record, failure = _read(lei, fetch, settings)
        else:
            with GuardedClient() as guarded:
                record, failure = _read(
                    lei, GuardedFetch(guarded, settings.timeout_seconds), settings
                )
    except Exception as error:  # noqa: BLE001 - the register must never stop a run
        logger.warning("French register source skipped: %s", type(error).__name__)
        return make_failure(None, "retrieval", "unreachable", message=UNAVAILABLE_MESSAGE)
    if record is not None:
        store(record)
    return failure
