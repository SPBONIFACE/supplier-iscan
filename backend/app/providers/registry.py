"""Resolution: which configuration a call uses, and the checks made before any network call.

`Providers.structuring()` and `Providers.retrieval()` return a client bound to one configuration:
the one selected for the role (the administrator's choice (#48), else the file's `roles`), or the
one a caller names. A run is given a `pinned` view, which selects the configurations recorded when
it started. The configuration must exist, support the role, be
`enabled` and have `verified_at` set, and its key setting must be set; otherwise the call is
refused before any adapter is built, and no other configuration is tried.
"""

import copy
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from app.limits.budget import BudgetGate
from app.providers.catalogue import (
    ROLES,
    ProviderCatalogue,
    ProviderConfigSpec,
    ProviderName,
    Role,
)
from app.providers.errors import (
    ProviderConfigurationRefused,
    ProviderError,
    ProviderSettingMissing,
    ProvidersNotReady,
)
from app.providers.interface import (
    RetrievalAdapter,
    RetrievalClient,
    StructuringAdapter,
    StructuringClient,
)
from app.providers.metering import UsageMeter

logger = logging.getLogger(__name__)

# The administrator's saved choice per role, read from the database at each call (never cached).
# A role without a choice is absent. A read that fails raises: it is never taken as "no choice".
ChoiceReader = Callable[[], Mapping[Role, str]]

StructuringFactory = Callable[[ProviderConfigSpec, str], StructuringAdapter]
RetrievalFactory = Callable[[ProviderConfigSpec, str], RetrievalAdapter]


@dataclass(frozen=True)
class AdapterFactories:
    """How to build the adapter of one (provider, api) pair for each role it supports.

    A factory receives the configuration and the API key; the key goes to the vendor SDK client
    and nowhere else.
    """

    structuring: StructuringFactory | None = None
    retrieval: RetrievalFactory | None = None


AdapterTable = Mapping[tuple[ProviderName, str], AdapterFactories]


def default_adapters() -> AdapterTable:
    # Imported here so that `app.providers` loads without importing every vendor SDK up front.
    from app.providers.adapters import ADAPTERS

    return ADAPTERS


class Providers:
    def __init__(
        self,
        catalogue: ProviderCatalogue,
        environ: Mapping[str, str] | None = None,
        adapters: AdapterTable | None = None,
        *,
        meter: UsageMeter,
        budget: BudgetGate | None = None,
        choices: ChoiceReader | None = None,
    ) -> None:
        self.catalogue = catalogue
        self._meter = meter
        # The per-run cost budget (#30): checked before every attempt of a run. Always given in
        # production (`app.main.load_providers`); the tests of other features may leave it out.
        self.budget = budget
        self._environ = os.environ if environ is None else environ
        self._adapters = adapters

        # Without a reader (self-check tools, evaluation, tests): the configuration default.
        self._choices = choices
        self._pinned: Mapping[Role, str] | None = None
        # True when the retrieval configuration of a pinned run is an administrator's choice.
        self.retrieval_chosen = False

    def pinned(
        self, recorded: Mapping[Role, str | None], *, retrieval_chosen: bool = False
    ) -> "Providers":
        """A view for one run: the recorded configurations, whatever is chosen since. A role
        without a record uses the configuration default, never the saved choice."""
        view = copy.copy(self)
        view._pinned = {
            role: recorded.get(role) or self.catalogue.default_for(role) for role in ROLES
        }
        view.retrieval_chosen = retrieval_chosen
        return view

    def defaults(self) -> dict[Role, str]:
        return {role: self.catalogue.default_for(role) for role in ROLES}

    def selections(self) -> Mapping[Role, str]:
        """The configuration id in effect for each role, both read from one state."""
        if self._pinned is not None:
            return self._pinned
        chosen = self._choices() if self._choices is not None else {}
        return {role: chosen.get(role) or self.catalogue.default_for(role) for role in ROLES}

    def selected(self, role: Role) -> str:
        return self.selections()[role]

    def key_present(self, setting: str) -> bool:
        """Set and not blank in this process."""
        return bool(self._environ.get(setting, "").strip())

    def unusable(self, role: Role, config_id: str) -> list[str]:
        """Why `config_id` cannot be used for `role` (empty: it can), as codes of the contract
        (ProviderUnusableReason). The same conditions as `resolve` and the client it builds."""
        config = self.catalogue.by_id.get(config_id)
        if config is None:
            return ["not_in_file"]
        if role not in config.roles:
            return ["wrong_role"]
        factories = self._factories(config)
        adapter = factories.structuring if role == "structuring" else factories.retrieval
        checks = (
            ("disabled", not config.enabled),
            ("not_verified", config.verified_at is None),
            ("key_not_set", not self.key_present(config.key_setting)),
            ("no_adapter", adapter is None),
        )
        return [reason for reason, applies in checks if applies]

    def resolve(self, role: Role, config_id: str | None = None) -> ProviderConfigSpec:
        """The approved configuration for `role`, or ProviderConfigurationRefused."""
        config_id = config_id or self.selected(role)
        config = self.catalogue.by_id.get(config_id)
        if config is None:
            raise ProviderConfigurationRefused(
                provider=None,
                config_id=config_id,
                reason="this configuration is not in the approved list; no other is tried.",
            )
        reason = None
        if role not in config.roles:
            reason = f"this configuration does not support the {role} role."
        elif not config.enabled:
            reason = "this configuration is disabled; no other is tried."
        elif config.verified_at is None:
            reason = "this configuration has not been verified, so it stays disabled."
        if reason is not None:
            raise ProviderConfigurationRefused(
                provider=config.provider, config_id=config.id, reason=reason
            )
        return config

    def _key(self, config: ProviderConfigSpec) -> str:
        value = self._environ.get(config.key_setting, "").strip()
        if not value:
            raise ProviderSettingMissing(
                provider=config.provider, config_id=config.id, setting=config.key_setting
            )
        return value

    def _factories(self, config: ProviderConfigSpec) -> AdapterFactories:
        adapters = self._adapters if self._adapters is not None else default_adapters()
        return adapters.get((config.provider, config.api), AdapterFactories())

    def _refused(self, config: ProviderConfigSpec, role: Role) -> ProviderConfigurationRefused:
        return ProviderConfigurationRefused(
            provider=config.provider,
            config_id=config.id,
            reason=f"no {role} adapter exists for this API.",
        )

    def structuring(self, config_id: str | None = None) -> StructuringClient:
        config = self.resolve("structuring", config_id)
        factory = self._factories(config).structuring
        if factory is None:
            raise self._refused(config, "structuring")
        return StructuringClient(
            config, factory(config, self._key(config)), self._meter, self.budget
        )

    def retrieval(self, config_id: str | None = None) -> RetrievalClient:
        config = self.resolve("retrieval", config_id)
        factory = self._factories(config).retrieval
        if factory is None:
            raise self._refused(config, "retrieval")
        return RetrievalClient(config, factory(config, self._key(config)), self._meter, self.budget)

    def missing_settings(self, selections: Mapping[Role, str] | None = None) -> list[str]:
        """Names (never values) of the key settings the selected configurations need and lack;
        of `selections` when given (`defaults()` while the database is down)."""
        missing = set()
        for config_id in (selections or self.selections()).values():
            config = self.catalogue.by_id.get(config_id)
            if config is not None and not self.key_present(config.key_setting):
                missing.add(config.key_setting)
        return sorted(missing)

    def problems(self) -> list[ProviderError]:
        """Every reason why a run could not start with the selected configurations."""
        problems: list[ProviderError] = []
        selections = self.selections()
        for role in ROLES:
            try:
                config = self.resolve(role, selections[role])
                self._key(config)
            except ProviderError as error:
                if all(str(error) != str(seen) for seen in problems):
                    problems.append(error)
        return problems

    def check_ready(self) -> None:
        """Run start (#13): raise ProvidersNotReady, naming settings and configurations only."""
        problems = self.problems()
        if problems:
            logger.warning("Providers not ready: %s", "; ".join(str(p) for p in problems))
            raise ProvidersNotReady(problems)
