"""Configurations, providers and calls for the provider-settings tests (#48, part 3)."""

from collections.abc import Mapping

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.db import Database
from app.models import LlmUsage, ProviderSetting
from app.providers import Providers
from app.providers.catalogue import ProviderCatalogue, ProviderConfigSpec
from app.providers.choice import DatabaseChoices
from app.providers.fake import FakeRetrievalAdapter, FakeStructuringAdapter, fake_adapters
from app.providers.metering import UsageMeter
from app.providers.store import sync_provider_configs
from app.providers.usage import DbUsageSink
from tests.providers.support import EUR_PER_USD, PRICES, SENTINEL_KEY, catalogue, config

# Every role can be served by the default of the other tests and by one other choice.
ENVIRON = {
    name: SENTINEL_KEY
    for name in ("GEMINI_API_KEY", "PERPLEXITY_API_KEY", "ANTHROPIC_API_KEY", "MISTRAL_API_KEY")
}


def configs(**changes: ProviderConfigSpec) -> list[ProviderConfigSpec]:
    """`structurer` and `searcher` are the defaults; `claude` serves both roles. `changes`
    replaces a configuration by id."""
    found = {
        item.id: item
        for item in (
            config("structurer"),
            config("searcher", "perplexity", "agent"),
            config("claude", "anthropic", "messages"),
            config("off", enabled=False),
            config("unverified", verified=False),
            config("keyless", "openai", "responses"),
            config("mistral-chat", "mistral", "chat_completions"),
            config("no-adapter", "mistral", "conversations"),
        )
    }
    return list({**found, **changes}.values())


def settings_catalogue(
    items: list[ProviderConfigSpec] | None = None,
    retrieval: str = "searcher",
    structuring: str = "structurer",
) -> ProviderCatalogue:
    return catalogue(*(items or configs()), retrieval=retrieval, structuring=structuring)


def build_providers(
    engine: Engine,
    cat: ProviderCatalogue | None = None,
    environ: Mapping[str, str] | None = None,
    structuring: FakeStructuringAdapter | None = None,
    retrieval: FakeRetrievalAdapter | None = None,
) -> Providers:
    """A `Providers` as `load_providers` builds it: it reads the saved choice from the database
    and meters into it. Two of them share nothing but the database."""
    cat = cat or settings_catalogue()
    adapters = dict(fake_adapters(cat, structuring=structuring, retrieval=retrieval))
    adapters.pop(("mistral", "conversations"), None)
    database = Database(None, engine)
    with Session(engine) as db:
        sync_provider_configs(db, cat)
    return Providers(
        cat,
        ENVIRON if environ is None else environ,
        adapters,
        meter=UsageMeter(PRICES, EUR_PER_USD, DbUsageSink(database)),
        choices=DatabaseChoices(database),
    )


def changes_of(engine: Engine) -> list[tuple[str, str | None, str | None]]:
    """The change records, oldest first: role, previous id, new id."""
    with Session(engine) as db:
        rows = db.scalars(select(ProviderSetting).order_by(ProviderSetting.seq))
        return [(r.role, r.previous_config_id, r.provider_config_id) for r in rows]


def calls_of(engine: Engine) -> list[tuple[str, str]]:
    """The metered calls, oldest first: role, configuration id."""
    with Session(engine) as db:
        rows = db.scalars(select(LlmUsage).order_by(LlmUsage.created_at, LlmUsage.id))
        return [(r.role, r.provider_config_id) for r in rows]
